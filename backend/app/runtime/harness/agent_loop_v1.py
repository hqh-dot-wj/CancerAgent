"""运行框架 agent-loop/1（docs/design/agent-v1.md 第 15 节）。

流程：渲染系统提示词和问题 → 自带检索、合并 context 引用的上游结果，发 retrieval.done →
没检索到时按 no_hit_policy 处理 → 按第 10.2 节的顺序组装消息 → 循环调模型，最多 max_steps 步 →
输出 text、citations，detail 记下每一步的模型、token 和路由决策。

上线以后行为不再改动：要改就新增 agent-loop/2，只有新发布的版本才用它（第 15.4 节）。
资料标记、上限这些安全检查在 prompting.py、引擎和 toolhub 里，永远按当前代码执行。

M2.1 不带工具：函数列表为空，模型总是直接回答。循环、调用次数和交回模型的结果已按 M2.3 的结构写好：
模型要调没提供的函数时，把「调用失败」包上 <tool_result> 标记交回，由它换个办法，节点不失败；
超过步数或调用次数才失败（STEP_LIMIT_EXCEEDED）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.agent.dsl import AGENT_HARNESS, AgentConfig, AgentHarness, NoHitFixedReply
from app.model_hub.domain import CanonicalMessage, ToolCallPart, ToolSpec
from app.runtime.engine.context import (
    HistoryTurn,
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    PlannedNode,
    failed,
)
from app.runtime.engine.events import RetrievalDoneData, RunEventName
from app.runtime.enums import RunErrorCode
from app.runtime.harness.calls import CallLog, call_model, chat_request, node_config
from app.runtime.harness.prompting import Prompt, assemble, tool_result_message
from app.runtime.harness.references import (
    Material,
    context_materials,
    merge_materials,
    paragraph_material,
    retrieve,
)

__all__ = ["AgentLoopV1"]

# M2.1 不绑工具；M2.3 换成第 13.4 节复查后留下的操作，名字用 function_name
NO_FUNCTIONS: tuple[ToolSpec, ...] = ()


def _unknown_function_results(calls: Sequence[ToolCallPart]) -> tuple[CanonicalMessage, ...]:
    return tuple(
        tool_result_message(
            call.id, call.name, f"调用失败：没有名为 {call.name} 的函数", is_error=True
        )
        for call in calls
    )


@dataclass
class _AgentRun:
    """一次执行的状态：失败时也要带上已经发生的用量和详情。"""

    node: PlannedNode
    ctx: NodeContext
    config: AgentConfig
    log: CallLog = field(default_factory=CallLog)
    facts: dict[str, Any] = field(default_factory=dict)

    def detail(self) -> dict[str, Any]:
        return {"harness": AGENT_HARNESS, **self.facts, "steps": self.log.steps}

    async def execute(self) -> NodeOutcome:
        ctx, config = self.ctx, self.config
        system = ctx.render(config.system_prompt)
        query = ctx.render(config.query)
        history = ctx.history(config.history_turns)
        materials = await self._gather(query, history)
        policy = config.knowledge.no_hit_policy if config.knowledge is not None else None
        if policy is not None and not materials:
            self.facts["no_hit"] = policy.mode
            if isinstance(policy, NoHitFixedReply):
                return self._fixed_reply(policy.text)
        prompt = assemble(
            Prompt(
                query=query,
                system=system,
                references=tuple(material.reference for material in materials),
                history=history,
            )
        )
        self.facts["history_turns"] = prompt.history_used
        text = await self._loop(prompt.messages)
        citations = [
            material.citation.model_dump(mode="json")
            for material in materials
            if material.citation is not None
        ]
        return NodeOutcome(
            status="succeeded",
            outputs={"text": text, "citations": citations},
            usage=self.log.total,
            detail=self.detail(),
        )

    async def _gather(self, query: str, history: Sequence[HistoryTurn]) -> tuple[Material, ...]:
        """自带检索在前，context 引用的上游结果在后，同一段落只留一次（第 15.1 节第 2 步）。"""
        ctx, config = self.ctx, self.config
        knowledge, context = config.knowledge, config.context
        own: tuple[Material, ...] = ()
        if knowledge is not None:
            search = ctx.render(knowledge.query) if knowledge.query.strip() else query
            found = await retrieve(
                ctx,
                kb_ids=knowledge.kb_ids,
                query=search,
                options=knowledge.options,
                history=history,
            )
            self.facts["retrieval"] = found.detail
            own = tuple(paragraph_material(paragraph) for paragraph in found.paragraphs)
        upstream = context_materials(ctx.resolve(context)) if context is not None else ()
        materials = merge_materials(own, upstream)
        if knowledge is not None or context is not None:
            self.facts["context_items"] = len(upstream)
            citations = [item.citation for item in materials if item.citation is not None]
            await ctx.emit(
                RunEventName.RETRIEVAL_DONE,
                RetrievalDoneData(node_id=self.node.id, citations=citations),
            )
        return materials

    def _fixed_reply(self, text: str) -> NodeOutcome:
        """没检索到、策略是固定回复：不调模型，文字同样经分接口流式转发（第 15.1 节第 3 步）。"""
        if text and self.ctx.streams_text():
            self.ctx.stream_text(text)
        return NodeOutcome(
            status="succeeded",
            outputs={"text": text, "citations": []},
            detail=self.detail(),
        )

    async def _loop(self, messages: tuple[CanonicalMessage, ...]) -> str:
        """模型正常结束（不再要调函数）循环就结束；各步的文本按顺序拼起来，和流式转发的一致。"""
        config, limits = self.config, self.config.limits
        stream = self.ctx.streams_text()
        texts: list[str] = []
        calls_made = 0
        for _ in range(limits.max_steps):
            request = chat_request(
                self.ctx,
                config.model,
                messages,
                fallback_models=config.fallback_models,
                max_output_tokens=limits.max_output_tokens,
                tools=NO_FUNCTIONS,
            )
            reply = await call_model(self.ctx, request, self.log, stream=stream)
            texts.append(reply.text)
            calls = reply.response.tool_calls
            if not calls:
                return "".join(texts)
            self.log.annotate(tool_calls=[{"id": call.id, "name": call.name} for call in calls])
            calls_made += len(calls)
            if calls_made > limits.max_tool_calls:
                message = f"工具调用超过 {limits.max_tool_calls} 次"
                raise NodeExecutionError(RunErrorCode.STEP_LIMIT_EXCEEDED, message)
            messages = (*messages, reply.response.message, *_unknown_function_results(calls))
        message = f"超过 {limits.max_steps} 步还没有结束"
        raise NodeExecutionError(RunErrorCode.STEP_LIMIT_EXCEEDED, message)


class AgentLoopV1:
    """agent-loop/1。无状态，整个进程共用一个实例。"""

    version: AgentHarness = AGENT_HARNESS

    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        run = _AgentRun(node, ctx, node_config(node, AgentConfig))
        try:
            return await run.execute()
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message, usage=run.log.total, detail=run.detail())
