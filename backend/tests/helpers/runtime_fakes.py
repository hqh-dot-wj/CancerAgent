"""运行时的测试替身（docs/design/agent-v1.md 第 21 节）。

- FakeNodeContext：执行器单测用的 NodeContext。变量从 values 里取（键是 (命名空间, 名字)，
  没有的抛 KeyError，免得拼错的名字悄悄变成 None）；模板按第 2.6 节的正则和替换规则渲染；
  事件、文本增量、计入的 token、上报的未命中查询、会话变量的赋值都按调用顺序记下来。
- planned()：按节点注册表把一个 DSL 节点包成 PlannedNode，出口和输出声明和引擎里算的一样。
- UnusedModelHub、UnusedRetrieval：纯逻辑节点的测试里占位，被调用就让测试失败。

已有的类和行为 R2 组的执行器测试在用：R1 组可以往这里加引擎测试要的替身，但不要改已有的。

文件末尾是 R1 组加的引擎替身：graph_of、ScriptedExecutor 和几种脚本、RecordingSteps、
engine_harness；再往后是 R4a 组加的暂停与恢复的替身：PausingExecutor、几种暂停和恢复的脚本、
pause_harness。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from app.agent.dsl import (
    DSL_VERSION,
    NODE_SPECS,
    AnyNode,
    ConstValue,
    Graph,
    NodeType,
    Ref,
    SnapshotBinding,
    ValueOrRef,
    VarType,
    element_of,
    node_handles,
)
from app.agent.enums import AgentKind
from app.iam.principal import Principal
from app.knowledge.retrieval import RetrievalRequest, RetrievalResult
from app.model_hub.domain import ChatRequest, ChatResponse, ChatStreamEvent, UsagePurpose
from app.runtime.engine.context import (
    AgentCall,
    AgentCallResult,
    BodyResult,
    BodyRound,
    FileValue,
    HistoryTurn,
    InputFile,
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    PlannedNode,
    RunCancelledError,
    RunMeta,
    RuntimeModelHub,
    RuntimeRetrieval,
    StepUsage,
    tool_call_context,
)
from app.runtime.engine.events import (
    EventModel,
    HumanInputItem,
    PendingForm,
    PendingTool,
    RunEventName,
    ToolConfirmationItem,
)
from app.runtime.enums import RunErrorCode
from app.toolhub.service import SkillOutputFile, ToolCallContext, ToolhubService
from tests.helpers.toolhub_fakes import UnusedToolhub

if TYPE_CHECKING:
    from app.core.redis import RunEventStream
    from app.runtime.engine.context import ResumeInput
    from app.runtime.engine.events import PendingItem
    from app.runtime.engine.execution import (
        ExecutionLimits,
        RunExecution,
        RunResult,
        RunServices,
        RunSpec,
    )
    from app.runtime.engine.modes import StartPoint
    from app.runtime.engine.pause_state import Carried
    from app.runtime.engine.plan import ExecutionPlan
    from app.runtime.engine.pool import VariablePool
    from app.runtime.engine.progress import Resume
    from app.runtime.engine.steps import StepRecord
    from app.runtime.pending import Resolved

# 和 app/agent/dsl/template.py 的 PLACEHOLDER_RE 同一条正则（第 2.6 节）；替身不依赖 A1 的实现
_PLACEHOLDER = re.compile(r"\{\{#([a-z][a-z0-9_]{0,31})\.([a-z][a-z0-9_]{0,63})#\}\}")

# FakeNodeContext 造待处理项用的固定时刻
FAKE_NOW = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)

TEST_PRINCIPAL = Principal(
    user_id="usr_tester",
    username="tester",
    display_name="测试用户",
    permissions=frozenset(),
    group_ids=frozenset({"grp_dev"}),
)


def run_meta(**overrides: Any) -> RunMeta:
    """默认是对话型的正式运行；测试按需覆盖字段，如 run_meta(debug=True, purpose=…)。"""
    values: dict[str, Any] = {
        "run_id": "run_test",
        "agent_id": "agent_test",
        "agent_version_id": "version_test",
        "kind": AgentKind.CHAT,
        "debug": False,
        "principal": TEST_PRINCIPAL,
        "department_id": "grp_dev",
        "conversation_id": "conv_test",
        "purpose": UsagePurpose.CHAT,
    }
    values.update(overrides)
    return RunMeta(**values)


def render_value(value: Any) -> str:
    """第 2.6 节的替换规则：字符串原样，null 为空串，其余按紧凑 JSON（不转义中文）。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def planned(node: AnyNode, kind: AgentKind = AgentKind.CHAT) -> PlannedNode:
    """把 DSL 节点包成执行计划里的节点。"""
    spec = NODE_SPECS[node.type]
    return PlannedNode(
        id=node.id,
        type=node.type,
        node=node,
        handles=tuple(node_handles(node)),
        outputs=tuple(spec.outputs(node.config, kind)),
        parent_id=node.parent_id,
    )


class UnusedModelHub:
    """不该调模型的测试用它占位。"""

    async def chat(self, request: ChatRequest) -> ChatResponse:
        raise AssertionError("这个测试不该调用模型")

    def chat_stream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
        raise AssertionError("这个测试不该调用模型")


class UnusedRetrieval:
    """不该检索的测试用它占位。"""

    async def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        raise AssertionError("这个测试不该调用检索")


@dataclass
class FakeNodeContext:
    """执行器单测用的 NodeContext；字段都可以在构造时覆盖，测试结束后读记录下来的列表。"""

    values: dict[tuple[str, str], Any] = field(default_factory=dict)
    meta: RunMeta = field(default_factory=run_meta)
    model_hub: RuntimeModelHub = field(default_factory=UnusedModelHub)
    retrieval: RuntimeRetrieval = field(default_factory=UnusedRetrieval)
    toolhub: ToolhubService = field(default_factory=UnusedToolhub)
    node_path: str = "n1"  # tool_call() 的节点路径
    node_id: str = "n1"  # 待处理项的 node_id
    now: datetime = FAKE_NOW  # 待处理项的 created_at
    pending_minutes: int = 30  # 工具确认的时长
    step_id: str = "step_test"
    attempt: int = 1
    streaming: bool = False  # streams_text() 的返回值：有回复节点在流式转发这个节点的 text
    turns: tuple[HistoryTurn, ...] = ()  # 旧的在前
    remaining: float = 60.0
    cancelled: bool = False
    max_run_tokens: int | None = None  # 设了就按它判断 TOKEN_LIMIT_EXCEEDED
    events: list[tuple[RunEventName, EventModel]] = field(default_factory=list)
    streamed: list[str] = field(default_factory=list)
    charged: list[StepUsage] = field(default_factory=list)
    missed: list[tuple[tuple[str, ...], str]] = field(default_factory=list)
    conversation: dict[str, Any] = field(default_factory=dict)  # assign_conversation 写入的
    # run_body 按它跑一轮（容器执行器的单测，M2.4）；没配时调到就失败
    body: Callable[[BodyRound], Awaitable[BodyResult]] | None = None
    rounds: list[BodyRound] = field(default_factory=list)
    # call_agent 按它给子运行的结果（子流程、智能体工具的单测，M2.4）；没配时调到就失败
    agents: Callable[[AgentCall], Awaitable[AgentCallResult]] | None = None
    agent_calls: list[AgentCall] = field(default_factory=list)
    saved: list[SkillOutputFile] = field(default_factory=list)  # save_output_files 记下的
    # load_input_files 按文件值的 id 从 stored 里取，没有的按过期失败；loaded 是每次要的
    stored: dict[str, InputFile] = field(default_factory=dict)
    loaded: list[list[Any]] = field(default_factory=list)

    def set(self, namespace: str, name: str, value: Any) -> FakeNodeContext:
        """放一个变量，返回自己，方便连写。"""
        self.values[(namespace, name)] = value
        return self

    def resolve(self, value: Ref | ValueOrRef) -> Any:
        if isinstance(value, ConstValue):
            return value.value
        key = (value.namespace, value.name)
        if key not in self.values:
            raise KeyError(f"FakeNodeContext 里没有变量 {value.dotted}")
        return self.values[key]

    def render(self, template: str) -> str:
        def replace(match: re.Match[str]) -> str:
            key = (match.group(1), match.group(2))
            if key not in self.values:
                raise KeyError(f"FakeNodeContext 里没有变量 {key[0]}.{key[1]}")
            return render_value(self.values[key])

        return _PLACEHOLDER.sub(replace, template)

    def history(self, turns: int) -> tuple[HistoryTurn, ...]:
        return self.turns[-turns:] if turns > 0 else ()

    def streams_text(self) -> bool:
        return self.streaming

    def stream_text(self, text: str) -> None:
        self.streamed.append(text)

    def assign_conversation(self, name: str, value: Any) -> None:
        self.conversation[name] = value
        self.values[("conv", name)] = value

    async def emit(self, event: RunEventName, data: EventModel) -> None:
        self.events.append((event, data))

    def check_cancelled(self) -> None:
        if self.cancelled:
            raise RunCancelledError

    def remaining_seconds(self) -> float:
        return self.remaining

    def charge_tokens(self, usage: StepUsage) -> None:
        self.charged.append(usage)
        if self.max_run_tokens is None:
            return
        used = sum(item.input_tokens + item.output_tokens for item in self.charged)
        if used > self.max_run_tokens:
            raise NodeExecutionError(RunErrorCode.TOKEN_LIMIT_EXCEEDED, "超过整次运行的 token 上限")

    def report_missed_query(self, kb_ids: tuple[str, ...], query: str) -> None:
        self.missed.append((kb_ids, query))

    def pending_confirmation(self, tool: PendingTool) -> ToolConfirmationItem:
        return ToolConfirmationItem(
            kind="tool_confirmation",
            item_id=f"item_{tool.operation}",
            node_id=self.node_id,
            step_id=self.step_id,
            created_at=self.now,
            deadline_at=self.now + timedelta(minutes=self.pending_minutes),
            tool=tool,
        )

    def pending_input(self, form: PendingForm, timeout_minutes: int) -> HumanInputItem:
        return HumanInputItem(
            kind="human_input",
            item_id=f"item_{self.node_id}",
            node_id=self.node_id,
            step_id=self.step_id,
            created_at=self.now,
            deadline_at=self.now + timedelta(minutes=timeout_minutes),
            form=form,
        )

    def tool_call(self, call_id: str) -> ToolCallContext:
        return tool_call_context(
            self.meta,
            step_id=self.step_id,
            node_path=self.node_path,
            call_id=call_id,
            deadline=self.remaining,
            attempt=self.attempt,
        )

    async def run_body(self, iteration: BodyRound) -> BodyResult:
        self.rounds.append(iteration)
        if self.body is None:
            raise NodeExecutionError(RunErrorCode.INTERNAL_ERROR, "FakeNodeContext 没有配 body")
        return await self.body(iteration)

    async def call_agent(self, call: AgentCall) -> AgentCallResult:
        self.agent_calls.append(call)
        if self.agents is None:
            raise NodeExecutionError(RunErrorCode.SUBFLOW_FAILED, "FakeNodeContext 没有配 agents")
        return await self.agents(call)

    async def save_output_files(self, files: Sequence[SkillOutputFile]) -> tuple[FileValue, ...]:
        self.saved.extend(files)
        return tuple(
            {"id": file.id, "name": file.name, "mime_type": file.mime_type, "size": file.size}
            for file in files
        )

    async def load_input_files(self, values: Sequence[Any]) -> tuple[InputFile, ...]:
        self.loaded.append(list(values))
        if any(value["id"] not in self.stored for value in values):
            raise NodeExecutionError(RunErrorCode.TOOL_FAILED, "FakeNodeContext 里没有这个文件")
        return tuple(self.stored[value["id"]] for value in values)

    def emitted(self, event: RunEventName) -> list[EventModel]:
        """某一种事件的 data，按发出的顺序。"""
        return [data for name, data in self.events if name == event]


# ---------------------------------------------------------------- 引擎测试的替身（R1 组加的）
#
# 不连库跑整张图：engine_harness() 编译执行计划、初始化变量池，纯逻辑节点用真的执行器，
# 其余节点交给 ScriptedExecutor；步骤记在 RecordingSteps，事件写进内存里的 Redis 流。
# 引擎模块在函数里导入：上面这些替身不跟着引擎的导入出错。

ENGINE_RUN_ID = uuid.UUID("01940000-0000-7000-8000-000000000001")
ENGINE_SYS: dict[str, Any] = {
    "user_id": TEST_PRINCIPAL.user_id,
    "user_name": TEST_PRINCIPAL.display_name,
    "department_names": ["研发部"],
    "agent_id": "agent_test",
    "run_id": str(ENGINE_RUN_ID),
    "conversation_id": "conv_test",
    "today": "2026-12-22",
    "now": "2026-12-22T09:30:00+08:00",
}
LOGIC_NODE_TYPES = frozenset(
    {
        NodeType.START,
        NodeType.IF_ELSE,
        NodeType.TEMPLATE,
        NodeType.VARIABLE_ASSIGNER,
        NodeType.ANSWER,
        NodeType.END,
    }
)

Script = Callable[[PlannedNode, NodeContext], Awaitable[NodeOutcome]]
EdgeSpec = tuple[str, str] | tuple[str, str, str]


def graph_of(
    kind: AgentKind,
    nodes: Sequence[Mapping[str, Any]],
    edges: Sequence[EdgeSpec],
    *,
    conversation: Sequence[Mapping[str, Any]] = (),
) -> Graph:
    """按 dict 拼一张图，不做发布校验；连线写 (source, target) 或 (source, handle, target)。"""

    def edge(spec: EdgeSpec) -> dict[str, str]:
        if len(spec) == 2:
            return {"source": spec[0], "target": spec[1]}
        return {"source": spec[0], "source_handle": spec[1], "target": spec[2]}

    return Graph.model_validate(
        {
            "dsl_version": DSL_VERSION,
            "kind": kind.value,
            "conversation_variables": list(conversation),
            "nodes": list(nodes),
            "edges": [edge(spec) for spec in edges],
        }
    )


def default_outputs(node: PlannedNode) -> dict[str, Any]:
    """按输出声明造一份合法的输出：字符串是「节点 id.名字」，数组是 []，其余 null。"""
    values: dict[str, Any] = {}
    for decl in node.outputs:
        if decl.type == VarType.STRING:
            values[decl.name] = f"{node.id}.{decl.name}"
        elif decl.type is not None and element_of(decl.type) is not None:
            values[decl.name] = []
        else:
            values[decl.name] = None
    return values


class ScriptedExecutor:
    """调模型、检索这类节点的替身：按节点 id 跑脚本，没写脚本的按 default_outputs 成功。"""

    def __init__(self, scripts: Mapping[str, Script] | None = None) -> None:
        self.scripts: dict[str, Script] = dict(scripts or {})
        self.calls: list[str] = []

    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        self.calls.append(node.id)
        script = self.scripts.get(node.id)
        if script is None:
            return NodeOutcome(status="succeeded", outputs=default_outputs(node))
        return await script(node, ctx)

    async def resume(self, node: PlannedNode, ctx: NodeContext, resumed: Any) -> NodeOutcome:
        raise AssertionError("M2.1 的节点不会暂停")


def streaming_script(chunks: Sequence[str], *, release: asyncio.Event | None = None) -> Script:
    """智能体、大模型节点的替身：有人转发时一段段写进分接口，每段之间让出事件循环；
    release 给了就等它设上再结束。text 输出是各段拼起来。"""

    async def run(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        for chunk in chunks:
            ctx.check_cancelled()
            if ctx.streams_text():
                ctx.stream_text(chunk)
            await asyncio.sleep(0)
        if release is not None:
            await release.wait()
        outputs = {**default_outputs(node), "text": "".join(chunks)}
        return NodeOutcome(status="succeeded", outputs=outputs)

    return run


def blocking_script(started: asyncio.Event | None = None) -> Script:
    """一直等到被取消；started 在开始时设上，测试据此知道节点在跑。"""

    async def run(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        if started is not None:
            started.set()
        await asyncio.Event().wait()
        raise AssertionError("不会走到这里")

    return run


def outcome_script(outcome: NodeOutcome) -> Script:
    """直接给出这个结果。"""

    async def run(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        return outcome

    return run


def executor_lookup(fake: Any) -> Callable[[NodeType], Any]:
    """纯逻辑节点用真的执行器，其余交给 fake。"""
    from app.runtime.nodes import executor_for

    def lookup(node_type: NodeType) -> Any:
        return executor_for(node_type) if node_type in LOGIC_NODE_TYPES else fake

    return lookup


class RecordingSteps:
    """StepSink：按 put 的顺序记下步骤当时的样子（StepRecord 可变，记的是副本）。"""

    def __init__(self) -> None:
        self.puts: list[StepRecord] = []

    def put(self, record: StepRecord) -> None:
        self.puts.append(dataclasses.replace(record))

    def final(self) -> list[StepRecord]:
        """每个步骤最后一次写入的样子，按步骤第一次出现的顺序。"""
        latest: dict[uuid.UUID, StepRecord] = {}
        for record in self.puts:
            latest[record.id] = record
        return list(latest.values())

    def of(self, node_id: str) -> StepRecord:
        """某个节点唯一的步骤（M2.1 每个节点最多跑一次）。"""
        found = [record for record in self.final() if record.node_id == node_id]
        if len(found) != 1:
            raise AssertionError(f"节点 {node_id} 有 {len(found)} 个步骤")
        return found[0]

    def statuses(self) -> dict[str, str]:
        return {record.node_id: record.status.value for record in self.final()}


@dataclass
class EngineHarness:
    execution: RunExecution
    steps: RecordingSteps
    stream: RunEventStream
    executor: ScriptedExecutor
    run_id: uuid.UUID = ENGINE_RUN_ID

    async def run(self) -> RunResult:
        return await self.execution.execute()

    async def events(self) -> list[tuple[str, dict[str, Any]]]:
        rows = await self.stream.read(str(self.run_id), count=100_000)
        return [(row.event_type, row.data) for row in rows]

    async def named(self, event: RunEventName) -> list[dict[str, Any]]:
        return [data for name, data in await self.events() if name == event.value]

    async def deltas(self) -> list[tuple[str, str]]:
        return [(data["node_id"], data["text"]) for data in await self.named(RunEventName.DELTA)]

    async def node_ends(self) -> dict[str, dict[str, Any]]:
        """各节点的 node.end（M2.1 每个节点最多一条），键是节点 id。"""
        return {data["node_id"]: data for data in await self.named(RunEventName.NODE_END)}


def engine_harness(
    graph: Graph,
    *,
    scripts: Mapping[str, Script] | None = None,
    inputs: Mapping[str, Any] | None = None,
    conversation: Mapping[str, Any] | None = None,
    history: tuple[HistoryTurn, ...] = (),
    limits: ExecutionLimits | None = None,
    debug: bool = False,
    toolhub: ToolhubService | None = None,
) -> EngineHarness:
    """toolhub 不给时调到就失败；脚本里跑真的执行器（如代码节点）时传 FakeToolhub。"""
    from app.core.redis import RunEventStream
    from app.runtime.engine.execution import ExecutionLimits, RunExecution, RunServices, RunSpec
    from app.runtime.engine.plan import compile_plan
    from app.runtime.engine.prepare import initial_pool
    from app.runtime.engine.publisher import EventPublisher
    from tests.conftest import FakeAsyncRedis

    plan = compile_plan(graph)
    pool = initial_pool(plan, ENGINE_SYS, conversation or {}, inputs or {})
    purpose = UsagePurpose.CHAT if graph.kind == AgentKind.CHAT else UsagePurpose.AGENT_TASK
    meta = run_meta(
        run_id=str(ENGINE_RUN_ID),
        kind=graph.kind,
        debug=debug,
        purpose=UsagePurpose.AGENT_DEBUG if debug else purpose,
    )
    default_limits = ExecutionLimits(
        max_parallel=4, max_node_executions=100, timeout_seconds=30, max_run_tokens=100_000
    )
    spec = RunSpec(
        run_id=ENGINE_RUN_ID,
        meta=meta,
        plan=plan,
        pool=pool,
        history=history,
        limits=limits or default_limits,
    )
    stream = RunEventStream(FakeAsyncRedis())
    executor = ScriptedExecutor(scripts)
    steps = RecordingSteps()
    services = RunServices(
        publisher=EventPublisher(stream, str(ENGINE_RUN_ID)),
        steps=steps,
        model_hub=UnusedModelHub(),
        retrieval=UnusedRetrieval(),
        toolhub=toolhub or UnusedToolhub(),
        executors=executor_lookup(executor),
    )
    return EngineHarness(RunExecution(spec, services), steps, stream, executor)


# ---------------------------------------------------------------- 暂停与恢复的替身（R4a 加的）
#
# pause_harness() 和 engine_harness() 一样不连库，但分段跑：start() 跑到暂停或结束；以暂停结束时
# 按 launcher 的写法把现场并进 state、用量写进 usage（都 JSON 往返一次，同存进库里再读出来），
# 再按顺序发待处理项事件。decide()、submit()、expire() 按接口和巡检的写法处理待处理项，
# resume() 像恢复认领那样读回现场接着跑。几段共用一个事件流、一份步骤记录和一个由测试推进的时钟。

ResumeScript = Callable[[PlannedNode, NodeContext, "ResumeInput"], Awaitable[NodeOutcome]]


@dataclass
class PauseClock:
    """monotonic 时钟和墙上时间一起走，只在 advance 时走。"""

    mono: float = 1000.0
    wall: datetime = FAKE_NOW

    def __call__(self) -> float:
        return self.mono

    def now(self) -> datetime:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += timedelta(seconds=seconds)


class PausingExecutor(ScriptedExecutor):
    """ScriptedExecutor 加上恢复：按节点 id 跑恢复脚本，记下每次交回来的 ResumeInput。"""

    def __init__(
        self,
        scripts: Mapping[str, Script] | None = None,
        resumes: Mapping[str, ResumeScript] | None = None,
    ) -> None:
        super().__init__(scripts)
        self.resumes: dict[str, ResumeScript] = dict(resumes or {})
        self.resumed: list[tuple[str, ResumeInput]] = []

    async def resume(self, node: PlannedNode, ctx: NodeContext, resumed: Any) -> NodeOutcome:
        self.resumed.append((node.id, resumed))
        script = self.resumes.get(node.id)
        if script is None:
            raise AssertionError(f"节点 {node.id} 没有恢复脚本")
        return await script(node, ctx, resumed)


def pending_tool(operation: str, *, side_effect: bool = True) -> PendingTool:
    return PendingTool(
        binding_id="bind_crm",
        operation=operation,
        title=f"{operation} 操作",
        tool_name="CRM",
        arguments={"operation": operation},
        side_effect=side_effect,
    )


def confirm_script(
    *operations: str,
    usage: StepUsage | None = None,
    detail: Mapping[str, Any] | None = None,
    before: Callable[[NodeContext], None] | None = None,
) -> Script:
    """一次要确认几个工具调用：返回 paused，每个操作一项待处理项，resume_data 记下操作名。

    before 在造待处理项之前调用（推进时钟、计 token 之类）。
    """

    async def run(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        if before is not None:
            before(ctx)
        items = tuple(ctx.pending_confirmation(pending_tool(op)) for op in operations)
        return NodeOutcome(
            status="paused",
            pending=items,
            resume_data={"operations": list(operations)},
            usage=usage,
            detail=None if detail is None else dict(detail),
        )

    return run


def verdicts_of(resumed: ResumeInput) -> str:
    """处理结果拼成一个串：approved、rejected、timeout，逗号分隔，顺序同交回来的。"""

    def verdict(resolution: Any) -> str:
        if resolution.timed_out:
            return "timeout"
        return "approved" if resolution.approved else "rejected"

    return ",".join(verdict(item) for item in resumed.resolutions)


def decided_script(
    *,
    usage: StepUsage | None = None,
    detail: Mapping[str, Any] | None = None,
    before: Callable[[NodeContext], None] | None = None,
) -> ResumeScript:
    """恢复后成功：text 输出是 verdicts_of 的串，其余按 default_outputs。"""

    async def resume(node: PlannedNode, ctx: NodeContext, resumed: ResumeInput) -> NodeOutcome:
        if before is not None:
            before(ctx)
        outputs = {**default_outputs(node), "text": verdicts_of(resumed)}
        return NodeOutcome(
            status="succeeded",
            outputs=outputs,
            usage=usage,
            detail=None if detail is None else dict(detail),
        )

    return resume


def repause_script(*operations: str) -> ResumeScript:
    """恢复后又要确认新的工具调用：再次暂停，resume_data 里记下上一轮的处理结果。"""

    async def resume(node: PlannedNode, ctx: NodeContext, resumed: ResumeInput) -> NodeOutcome:
        items = tuple(ctx.pending_confirmation(pending_tool(op)) for op in operations)
        data = {"operations": list(operations), "before": verdicts_of(resumed)}
        return NodeOutcome(status="paused", pending=items, resume_data=data)

    return resume


def pause_lookup(fake: Any, also: frozenset[NodeType] = frozenset()) -> Callable[[NodeType], Any]:
    """纯逻辑节点、人工输入节点和 also 里的节点用真的执行器，其余交给 fake。"""
    from app.runtime.nodes import executor_for

    real = LOGIC_NODE_TYPES | {NodeType.HUMAN_INPUT} | also

    def lookup(node_type: NodeType) -> Any:
        return executor_for(node_type) if node_type in real else fake

    return lookup


def _json_round_trip(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


@dataclass
class PauseHarness:
    plan: ExecutionPlan
    meta: RunMeta
    limits: ExecutionLimits
    pool: VariablePool  # 开始时的变量池
    clock: PauseClock
    executor: PausingExecutor
    steps: RecordingSteps
    stream: RunEventStream
    first: Resume | None = None  # 第一段的起点：从这里往下跑时是基准运行的进度
    state: dict[str, Any] = field(default_factory=dict)  # 同 run.state
    usage: dict[str, Any] = field(default_factory=dict)  # 同 run.usage
    results: list[RunResult] = field(default_factory=list)
    current: RunExecution | None = None  # 正在跑的这一段，测试里可以 cancel
    toolhub: ToolhubService = field(default_factory=UnusedToolhub)
    real: frozenset[NodeType] = frozenset()  # 另外用真的执行器的节点类型，如工具节点
    run_id: uuid.UUID = ENGINE_RUN_ID

    def _services(self) -> RunServices:
        from app.runtime.engine.execution import RunServices
        from app.runtime.engine.publisher import EventPublisher

        return RunServices(
            publisher=EventPublisher(self.stream, str(self.run_id)),
            steps=self.steps,
            model_hub=UnusedModelHub(),
            retrieval=UnusedRetrieval(),
            toolhub=self.toolhub,
            executors=pause_lookup(self.executor, self.real),
            clock=self.clock,
            now=self.clock.now,
        )

    def _spec(self, pool: VariablePool, carried: Carried | None = None) -> RunSpec:
        from app.runtime.engine.execution import RunSpec

        return RunSpec(
            run_id=self.run_id,
            meta=self.meta,
            plan=self.plan,
            pool=pool,
            history=(),
            limits=self.limits,
            resume=self.first if carried is None else carried.resume,
            carried=carried,
        )

    async def _segment(self, spec: RunSpec) -> RunResult:
        from app.runtime.engine.execution import RunExecution
        from app.runtime.engine.launcher import parking, pending_event
        from app.runtime.engine.publisher import EventPublisher

        self.current = RunExecution(spec, self._services())
        result = await self.current.execute()
        self.results.append(result)
        if result.pause is None:
            return result
        parked = parking(result, result.pause)
        self.state = _json_round_trip({**self.state, **parked.state})
        self.usage = _json_round_trip(parked.usage)
        publisher = EventPublisher(self.stream, str(self.run_id))
        for item in result.pause.pending:
            await publisher.publish(pending_event(item), item)
        return result

    async def start(self) -> RunResult:
        return await self._segment(self._spec(self.pool))

    def pending(self) -> list[PendingItem]:
        from app.runtime.engine.pause_state import stored_pending

        return stored_pending(self.state)

    def item(self, item_id: str) -> PendingItem:
        return next(item for item in self.pending() if item.item_id == item_id)

    def settle(self, resolved: Sequence[Resolved]) -> list[PendingItem]:
        """同接口、巡检写回的：去掉处理掉的项，记下处理结果。返回剩下的。"""
        from app.runtime.engine.pause_state import PENDING_STATE_KEY, RESOLUTIONS_STATE_KEY
        from app.runtime.pending import settle

        write, remaining = settle(self.state, resolved)
        patch = {PENDING_STATE_KEY: write.pending, RESOLUTIONS_STATE_KEY: write.resolutions}
        self.state = _json_round_trip({**self.state, **patch})
        return remaining

    def decide(self, *decisions: tuple[str, bool]) -> list[PendingItem]:
        """处理工具确认：(item_id, 是否同意)。"""
        from app.runtime.engine.pause_state import StoredResolution
        from app.runtime.pending import Resolved

        return self.settle(
            [
                Resolved(self.item(item_id), StoredResolution(approved=approved))
                for item_id, approved in decisions
            ]
        )

    def submit(self, item_id: str, action_id: str, values: Mapping[str, Any]) -> list[PendingItem]:
        """提交人工输入，按表单校验（不合法抛 HUMAN_INPUT_INVALID）。"""
        from app.runtime.engine.events import HumanInputItem
        from app.runtime.engine.pause_state import StoredResolution
        from app.runtime.pending import Resolved
        from app.runtime.pending_form import form_values

        item = self.item(item_id)
        assert isinstance(item, HumanInputItem)
        checked = form_values(item.form, action_id, values)
        resolution = StoredResolution(action_id=action_id, values=checked)
        return self.settle([Resolved(item, resolution)])

    def expire(self) -> list[PendingItem]:
        """巡检：此刻（时钟的墙上时间）到期的按超时处理。返回剩下的。"""
        from app.runtime.pending import expired_items

        return self.settle(expired_items(self.pending(), self.clock.now()))

    async def resume(self) -> RunResult:
        """同恢复认领：读回现场，state.paused、state.resolutions 置空，接着跑。"""
        from app.runtime.engine.pause_state import (
            PAUSED_STATE_KEY,
            RESOLUTIONS_STATE_KEY,
            carried_from,
        )
        from app.runtime.engine.pool import VariablePool
        from app.runtime.engine.runs import POOL_STATE_KEY

        carried = carried_from(self.state, self.usage)
        pool = VariablePool.from_state(self.state[POOL_STATE_KEY])
        self.state = {**self.state, PAUSED_STATE_KEY: None, RESOLUTIONS_STATE_KEY: None}
        return await self._segment(self._spec(pool, carried))

    async def events(self) -> list[tuple[str, dict[str, Any]]]:
        rows = await self.stream.read(str(self.run_id), count=100_000)
        return [(row.event_type, row.data) for row in rows]

    async def names(self) -> list[str]:
        return [name for name, _data in await self.events()]

    async def named(self, event: RunEventName) -> list[dict[str, Any]]:
        return [data for name, data in await self.events() if name == event.value]


def pause_harness(
    graph: Graph,
    *,
    scripts: Mapping[str, Script] | None = None,
    resumes: Mapping[str, ResumeScript] | None = None,
    inputs: Mapping[str, Any] | None = None,
    limits: ExecutionLimits | None = None,
    clock: PauseClock | None = None,
    point: StartPoint | None = None,
    toolhub: ToolhubService | None = None,
    bindings: Mapping[str, SnapshotBinding] | None = None,
    real: frozenset[NodeType] = frozenset(),
) -> PauseHarness:
    """point 给了就按它开始（engine/modes.py 的 start_point：单节点试跑、从这里往下跑），
    否则从开始节点跑整张图。工具节点要用真的执行器时给 toolhub、快照里的 bindings 和
    real={NodeType.TOOL}。"""
    from app.core.redis import RunEventStream
    from app.runtime.engine.execution import ExecutionLimits
    from app.runtime.engine.modes import StartPoint
    from app.runtime.engine.plan import compile_plan
    from app.runtime.engine.prepare import initial_pool
    from tests.conftest import FakeAsyncRedis

    if point is None:
        plan = compile_plan(graph)
        point = StartPoint(plan, initial_pool(plan, ENGINE_SYS, {}, inputs or {}))
    purpose = UsagePurpose.CHAT if graph.kind == AgentKind.CHAT else UsagePurpose.AGENT_TASK
    meta = run_meta(
        run_id=str(ENGINE_RUN_ID), kind=graph.kind, purpose=purpose, bindings=dict(bindings or {})
    )
    default_limits = ExecutionLimits(
        max_parallel=4, max_node_executions=100, timeout_seconds=30, max_run_tokens=100_000
    )
    return PauseHarness(
        plan=point.plan,
        meta=meta,
        limits=limits or default_limits,
        pool=point.pool,
        clock=clock or PauseClock(),
        executor=PausingExecutor(scripts, resumes),
        steps=RecordingSteps(),
        stream=RunEventStream(FakeAsyncRedis()),
        first=point.resume,
        toolhub=toolhub or UnusedToolhub(),
        real=real,
    )
