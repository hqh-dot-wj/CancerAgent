"""运行框架 agent-loop/1（docs/design/agent-v1.md 第 15 节）。

流程：渲染系统提示词和问题 → 自带检索、合并 context 引用的上游结果，发 retrieval.done →
没检索到时按 no_hit_policy 处理 → 按第 10.2 节的顺序组装消息 → 循环调模型，最多 max_steps 步 →
输出 text、citations，detail 记下每一步的模型、token 和路由决策，以及工具调用（tool_calls）。

上线以后行为不再改动：要改就新增 agent-loop/2，只有新发布的版本才用它（第 15.4 节）。
资料标记、确认、上限这些安全检查在 prompting.py、runtime/tool_calls.py、引擎和 toolhub 里，
永远按当前代码执行。

工具（M2.3，见 tools.py）：函数列表取 config.tool_binding_ids 里快照记下、现在仍可调用的操作。
模型一轮要调几个函数时按顺序处理，需要确认的整轮一起暂停：循环的状态作为 resume_data 交出去
（结构见 loop_state.py），恢复后先把这一轮的结果补齐，再接着循环；步数、调用次数接着算。
没绑工具时函数列表为空，和 M2.1 一样：模型要调没提供的函数时交回「调用失败」，由它换个办法。
智能体工具（M2.4，见 agent_tools.py）跟在操作后面，调用时跑一个子运行，不请用户确认。
超过步数或调用次数才失败（STEP_LIMIT_EXCEEDED）；最后一步模型还要调工具时不再执行、也不暂停，
直接按超过步数失败，结果反正交不回模型。

用量：每次调模型只把这一次计入整次运行（call_model 里的 ctx.charge_tokens），暂停前的不会再计一遍；
NodeOutcome.usage 是这个步骤到此为止的合计，暂停时也带上，恢复后接着加，引擎拿它整个覆盖步骤的用量。
"""

from __future__ import annotations

from collections.abc import Awaitable, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.agent.dsl import AGENT_HARNESS, AgentConfig, AgentHarness, NoHitFixedReply
from app.model_hub.domain import CanonicalMessage, ToolCallPart
from app.runtime.engine.context import (
    HistoryTurn,
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    PlannedNode,
    ResumeInput,
    failed,
)
from app.runtime.engine.events import RetrievalDoneData, RunEventName, ToolConfirmationItem
from app.runtime.enums import RunErrorCode
from app.runtime.harness.agent_tools import agent_functions
from app.runtime.harness.arguments import history_message
from app.runtime.harness.calls import call_model, chat_request, node_config
from app.runtime.harness.loop_state import LoopState
from app.runtime.harness.prompting import Prompt, assemble
from app.runtime.harness.references import (
    Material,
    context_materials,
    merge_materials,
    paragraph_material,
    retrieve,
)
from app.runtime.harness.tools import NO_FUNCTIONS, FunctionTable, ToolTurn, load_functions

__all__ = ["AgentLoopV1"]


@dataclass
class _AgentRun:
    """一次执行（或一次恢复）的状态：失败时也要带上已经发生的用量和详情。"""

    node: PlannedNode
    ctx: NodeContext
    config: AgentConfig
    state: LoopState = field(default_factory=LoopState)
    table: FunctionTable = NO_FUNCTIONS

    def detail(self) -> dict[str, Any]:
        state = self.state
        detail: dict[str, Any] = {"harness": AGENT_HARNESS, **state.facts, "steps": state.log.steps}
        if state.records:
            detail["tool_calls"] = state.records
        return detail

    async def execute(self) -> NodeOutcome:
        ctx, config, state = self.ctx, self.config, self.state
        system = ctx.render(config.system_prompt)
        query = ctx.render(config.query)
        history = ctx.history(config.history_turns)
        materials = await self._gather(query, history)
        policy = config.knowledge.no_hit_policy if config.knowledge is not None else None
        if policy is not None and not materials:
            state.facts["no_hit"] = policy.mode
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
        state.facts["history_turns"] = prompt.history_used
        state.messages = list(prompt.messages)
        state.citations = [
            material.citation.model_dump(mode="json")
            for material in materials
            if material.citation is not None
        ]
        self.table = await self._functions()
        return await self._loop()

    async def resume(self, resumed: ResumeInput) -> NodeOutcome:
        """先按处理结果把暂停那一轮的调用补齐，再接着循环；函数列表按现在的定义重新取。"""
        self.state = LoopState.from_state(resumed.data)
        self.table = await self._functions()
        turn = ToolTurn(self.ctx, self.node.id, self.table, self.state.records, log=self.state.log)
        results = await turn.settle(self.state.turn, resumed.resolutions)
        self.state.turn = []
        self.state.messages.extend(results)
        return await self._loop()

    async def _functions(self) -> FunctionTable:
        """工具绑定的操作，加上智能体工具（第 28.1 节）。"""
        table = await load_functions(self.ctx, self.config.tool_binding_ids)
        agents = agent_functions(self.ctx.meta, self.node.id, self.config.agent_tools)
        return table.with_agents(agents)

    async def _gather(self, query: str, history: Sequence[HistoryTurn]) -> tuple[Material, ...]:
        """自带检索在前，context 引用的上游结果在后，同一段落只留一次（第 15.1 节第 2 步）。"""
        ctx, config, facts = self.ctx, self.config, self.state.facts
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
            facts["retrieval"] = found.detail
            own = tuple(paragraph_material(paragraph) for paragraph in found.paragraphs)
        upstream = context_materials(ctx.resolve(context)) if context is not None else ()
        materials = merge_materials(own, upstream)
        if knowledge is not None or context is not None:
            facts["context_items"] = len(upstream)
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

    async def _loop(self) -> NodeOutcome:
        """模型正常结束（不再要调函数）循环就结束；各步的文本按顺序拼起来，和流式转发的一致。"""
        state, config, limits = self.state, self.config, self.config.limits
        stream = self.ctx.streams_text()
        functions = self.table.specs
        while state.steps < limits.max_steps:
            request = chat_request(
                self.ctx,
                config.model,
                state.messages,
                fallback_models=config.fallback_models,
                max_output_tokens=limits.max_output_tokens,
                tools=functions,
            )
            state.steps += 1
            reply = await call_model(self.ctx, request, state.log, stream=stream)
            state.texts.append(reply.text)
            calls = reply.response.tool_calls
            if not calls:
                return self._succeeded()
            pending = await self._call_tools(reply.response.message, calls)
            if pending:
                return self._paused(pending)
        raise self._out_of_steps()

    def _out_of_steps(self) -> NodeExecutionError:
        message = f"超过 {self.config.limits.max_steps} 步还没有结束"
        return NodeExecutionError(RunErrorCode.STEP_LIMIT_EXCEEDED, message)

    async def _call_tools(
        self, message: CanonicalMessage, calls: Sequence[ToolCallPart]
    ) -> tuple[ToolConfirmationItem, ...]:
        """处理一轮回复里的调用；有要确认的就把这一轮留在 state.turn 里，返回待处理项。

        已经是最后一步时不再执行：结果没有机会交回模型，有副作用的调用白做了还让节点失败。
        """
        state, limits = self.state, self.config.limits
        state.log.annotate(tool_calls=[{"id": call.id, "name": call.name} for call in calls])
        state.calls += len(calls)
        if state.calls > limits.max_tool_calls:
            message_text = f"工具调用超过 {limits.max_tool_calls} 次"
            raise NodeExecutionError(RunErrorCode.STEP_LIMIT_EXCEEDED, message_text)
        if state.steps >= limits.max_steps:
            raise self._out_of_steps()
        state.messages.append(history_message(message))
        tools = ToolTurn(self.ctx, self.node.id, self.table, state.records, log=state.log)
        turn = await tools.run(calls)
        if turn.pending:
            state.turn = list(turn.slots)
            return turn.pending
        state.messages.extend(slot for slot in turn.slots if isinstance(slot, CanonicalMessage))
        return ()

    def _succeeded(self) -> NodeOutcome:
        state = self.state
        return NodeOutcome(
            status="succeeded",
            outputs={"text": "".join(state.texts), "citations": state.citations},
            usage=state.log.total,
            detail=self.detail(),
        )

    def _paused(self, pending: tuple[ToolConfirmationItem, ...]) -> NodeOutcome:
        """整轮一起暂停：等确认的调用在详情里记为 pending，用量带上到此为止的合计。"""
        state = self.state
        return NodeOutcome(
            status="paused",
            usage=state.log.total,
            detail=self.detail(),
            pending=pending,
            resume_data=state.to_state(),
        )


async def _guarded(run: _AgentRun, work: Awaitable[NodeOutcome]) -> NodeOutcome:
    try:
        return await work
    except NodeExecutionError as exc:
        return failed(exc.code, exc.message, usage=run.state.log.total, detail=run.detail())


class AgentLoopV1:
    """agent-loop/1。无状态，整个进程共用一个实例。"""

    version: AgentHarness = AGENT_HARNESS

    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        run = _AgentRun(node, ctx, node_config(node, AgentConfig))
        return await _guarded(run, run.execute())

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome:
        """接着暂停前的循环往下跑；模型拿到结果后又要调需确认的工具时，可以再次暂停。"""
        run = _AgentRun(node, ctx, node_config(node, AgentConfig))
        return await _guarded(run, run.resume(resumed))
