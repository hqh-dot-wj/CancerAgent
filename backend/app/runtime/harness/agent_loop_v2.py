"""运行框架 agent-loop/2（docs/design/store-v1.md 10.3、11.3）：从 agent-loop/1 复制出来，加上技能。

流程、步数和次数的上限、暂停和恢复、用量的算法都同 agent-loop/1（见 agent_loop_v1.py 开头）。
多出来的：
- 绑了技能时，系统提示词末尾加技能目录，工具之外再给三个函数（skills.py）。一轮里混着调时仍按
  模型给的顺序处理，要确认的最后一起暂停（skill_turn.py）；三种调用都计入 max_tool_calls；
- resume_data 比 agent-loop/1 多一项 skills：激活过哪些技能的哪个版本、跑没跑过脚本；
- 输出多一个 files：节点成功结束时，跑过脚本的取出工作区 outputs/ 下的文件，记进 run_file；
  没跑过的是空数组。取不出来时节点失败；超出个数上限没取的记进 detail.files_skipped。
不绑技能时，行为和 agent-loop/1 一样。

ModelLoop 是循环本身，智能体节点和技能节点（nodes/skill.py）共用。第一轮的消息怎么拼、
成功以后给哪些输出，由节点自己定。
"""

from __future__ import annotations

from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.agent.dsl import (
    SKILL_HARNESS,
    AgentConfig,
    AgentHarness,
    AgentLimits,
    ModelSelection,
    NoHitFixedReply,
)
from app.model_hub.domain import CanonicalMessage, ToolCallPart
from app.runtime.engine.context import (
    TOOL_NODE_CALL_ID,
    FileValue,
    HistoryTurn,
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    PlannedNode,
    Resolution,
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
from app.runtime.harness.skill_turn import SkillTurn
from app.runtime.harness.skills import NO_SKILLS, SkillMemory, SkillTable, load_skills
from app.runtime.harness.tools import NO_FUNCTIONS, FunctionTable, load_functions
from app.runtime.tool_calls import toolhub_error

__all__ = ["AgentLoopV2", "LoopSettings", "ModelLoop", "guarded"]

SKILLS_STATE_KEY = "skills"
FILES_SKIPPED_KEY = "files_skipped"
EXPORT_FAILED_MESSAGE = "没能取出产出的文件"


@dataclass(frozen=True, slots=True)
class LoopSettings:
    """循环要用的配置；备用模型只有智能体节点有。"""

    model: ModelSelection
    limits: AgentLimits
    fallback_models: tuple[str, ...] = ()


@dataclass
class ModelLoop:
    """一次执行（或一次恢复）的循环和它的状态：失败时也要带上已经发生的用量和详情。"""

    node: PlannedNode
    ctx: NodeContext
    settings: LoopSettings
    state: LoopState = field(default_factory=LoopState)
    memory: SkillMemory = field(default_factory=SkillMemory)
    table: FunctionTable = NO_FUNCTIONS
    skills: SkillTable = NO_SKILLS

    @property
    def text(self) -> str:
        """各步的文本按顺序拼起来，和流式转发的一致。"""
        return "".join(self.state.texts)

    def detail(self) -> dict[str, Any]:
        state = self.state
        detail: dict[str, Any] = {"harness": SKILL_HARNESS, **state.facts, "steps": state.log.steps}
        if state.records:
            detail["tool_calls"] = state.records
        return detail

    def restore(self, data: Mapping[str, Any]) -> None:
        self.state = LoopState.from_state(data)
        self.memory = SkillMemory.from_state(data.get(SKILLS_STATE_KEY))

    async def settle(self, resolutions: Sequence[Resolution]) -> None:
        """恢复：按处理结果把暂停那一轮的调用补齐，之后接着 run。"""
        state = self.state
        results = await self._turn().settle(state.turn, resolutions)
        state.turn = []
        state.messages.extend(results)

    async def run(self) -> tuple[ToolConfirmationItem, ...]:
        """调模型，直到它不再要调函数；有要确认的调用就停下，返回待处理项。"""
        state, settings = self.state, self.settings
        stream = self.ctx.streams_text()
        functions = (*self.table.specs, *self.skills.specs)
        while state.steps < settings.limits.max_steps:
            request = chat_request(
                self.ctx,
                settings.model,
                state.messages,
                fallback_models=settings.fallback_models,
                max_output_tokens=settings.limits.max_output_tokens,
                tools=functions,
            )
            state.steps += 1
            reply = await call_model(self.ctx, request, state.log, stream=stream)
            state.texts.append(reply.text)
            calls = reply.response.tool_calls
            if not calls:
                state.messages.append(reply.response.message)
                return ()
            pending = await self._call_tools(reply.response.message, calls)
            if pending:
                return pending
        raise self._out_of_steps()

    async def export_files(self) -> list[FileValue]:
        """跑过脚本的才有产出：取出工作区 outputs/ 下的文件，记下来，换成文件值。"""
        if not self.memory.ran:
            return []
        self.ctx.check_cancelled()
        export = await self.ctx.toolhub.export_skill_files(self.ctx.tool_call(TOOL_NODE_CALL_ID))
        if export.status != "succeeded":
            error = toolhub_error(export.error_code, export.error_message or EXPORT_FAILED_MESSAGE)
            raise NodeExecutionError(error.code, error.message)
        if export.skipped:
            self.state.facts[FILES_SKIPPED_KEY] = export.skipped
        if not export.files:
            return []
        return list(await self.ctx.save_output_files(export.files))

    def succeeded(self, outputs: Mapping[str, Any]) -> NodeOutcome:
        return NodeOutcome(
            status="succeeded", outputs=outputs, usage=self.state.log.total, detail=self.detail()
        )

    def paused(self, pending: tuple[ToolConfirmationItem, ...]) -> NodeOutcome:
        """整轮一起暂停：等确认的调用在详情里记为 pending，用量带上到此为止的合计。"""
        return NodeOutcome(
            status="paused",
            usage=self.state.log.total,
            detail=self.detail(),
            pending=pending,
            resume_data={**self.state.to_state(), SKILLS_STATE_KEY: self.memory.to_state()},
        )

    def _turn(self) -> SkillTurn:
        return SkillTurn(
            self.ctx,
            self.node.id,
            self.table,
            self.state.records,
            log=self.state.log,
            skills=self.skills,
            memory=self.memory,
        )

    def _out_of_steps(self) -> NodeExecutionError:
        message = f"超过 {self.settings.limits.max_steps} 步还没有结束"
        return NodeExecutionError(RunErrorCode.STEP_LIMIT_EXCEEDED, message)

    async def _call_tools(
        self, message: CanonicalMessage, calls: Sequence[ToolCallPart]
    ) -> tuple[ToolConfirmationItem, ...]:
        """处理一轮回复里的调用；有要确认的就把这一轮留在 state.turn 里，返回待处理项。

        已经是最后一步时不再执行：结果没有机会交回模型，有副作用的调用白做了还让节点失败。
        """
        state, limits = self.state, self.settings.limits
        state.log.annotate(tool_calls=[{"id": call.id, "name": call.name} for call in calls])
        state.calls += len(calls)
        if state.calls > limits.max_tool_calls:
            message_text = f"工具调用超过 {limits.max_tool_calls} 次"
            raise NodeExecutionError(RunErrorCode.STEP_LIMIT_EXCEEDED, message_text)
        if state.steps >= limits.max_steps:
            raise self._out_of_steps()
        state.messages.append(history_message(message))
        turn = await self._turn().run(calls)
        if turn.pending:
            state.turn = list(turn.slots)
            return turn.pending
        state.messages.extend(slot for slot in turn.slots if isinstance(slot, CanonicalMessage))
        return ()


async def guarded(loop: ModelLoop, work: Awaitable[NodeOutcome]) -> NodeOutcome:
    try:
        return await work
    except NodeExecutionError as exc:
        return failed(exc.code, exc.message, usage=loop.state.log.total, detail=loop.detail())


# ---------------------------------------------------------------- 智能体节点


@dataclass(frozen=True, slots=True)
class _AgentRun:
    loop: ModelLoop
    config: AgentConfig

    async def execute(self) -> NodeOutcome:
        loop, config = self.loop, self.config
        ctx, state = loop.ctx, loop.state
        system = ctx.render(config.system_prompt)
        query = ctx.render(config.query)
        history = ctx.history(config.history_turns)
        materials = await self._gather(query, history)
        policy = config.knowledge.no_hit_policy if config.knowledge is not None else None
        if policy is not None and not materials:
            state.facts["no_hit"] = policy.mode
            if isinstance(policy, NoHitFixedReply):
                return self._fixed_reply(policy.text)
        loop.skills = await load_skills(ctx, config.skill_binding_ids)
        prompt = assemble(
            Prompt(
                query=query,
                system=system,
                tool_notes=loop.skills.catalog,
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
        loop.table = await self._functions()
        return await self._finish(await loop.run())

    async def resume(self, resumed: ResumeInput) -> NodeOutcome:
        """函数和技能按现在的定义重新取，再把暂停那一轮补齐，接着循环。"""
        loop = self.loop
        loop.restore(resumed.data)
        loop.skills = await load_skills(loop.ctx, self.config.skill_binding_ids)
        loop.table = await self._functions()
        await loop.settle(resumed.resolutions)
        return await self._finish(await loop.run())

    async def _functions(self) -> FunctionTable:
        """工具绑定的操作，加上智能体工具（agent-v1.md 第 28.1 节）。"""
        ctx, config = self.loop.ctx, self.config
        table = await load_functions(ctx, config.tool_binding_ids)
        return table.with_agents(agent_functions(ctx.meta, self.loop.node.id, config.agent_tools))

    async def _gather(self, query: str, history: Sequence[HistoryTurn]) -> tuple[Material, ...]:
        """自带检索在前，context 引用的上游结果在后，同一段落只留一次（第 15.1 节第 2 步）。"""
        ctx, config, facts = self.loop.ctx, self.config, self.loop.state.facts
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
                RetrievalDoneData(node_id=self.loop.node.id, citations=citations),
            )
        return materials

    def _fixed_reply(self, text: str) -> NodeOutcome:
        """没检索到、策略是固定回复：不调模型，文字同样经分接口流式转发（第 15.1 节第 3 步）。"""
        ctx = self.loop.ctx
        if text and ctx.streams_text():
            ctx.stream_text(text)
        return self.loop.succeeded({"text": text, "citations": [], "files": []})

    async def _finish(self, pending: tuple[ToolConfirmationItem, ...]) -> NodeOutcome:
        loop = self.loop
        if pending:
            return loop.paused(pending)
        files = await loop.export_files()
        outputs = {"text": loop.text, "citations": loop.state.citations, "files": files}
        return loop.succeeded(outputs)


class AgentLoopV2:
    """agent-loop/2。无状态，整个进程共用一个实例。"""

    version: AgentHarness = SKILL_HARNESS

    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        run = _agent_run(node, ctx)
        return await guarded(run.loop, run.execute())

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome:
        """接着暂停前的循环往下跑；模型拿到结果后又要调需确认的函数时，可以再次暂停。"""
        run = _agent_run(node, ctx)
        return await guarded(run.loop, run.resume(resumed))


def _agent_run(node: PlannedNode, ctx: NodeContext) -> _AgentRun:
    config = node_config(node, AgentConfig)
    settings = LoopSettings(config.model, config.limits, tuple(config.fallback_models))
    return _AgentRun(ModelLoop(node, ctx, settings), config)
