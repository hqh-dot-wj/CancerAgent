"""运行时的测试替身（docs/design/agent-v1.md 第 21 节）。

- FakeNodeContext：执行器单测用的 NodeContext。变量从 values 里取（键是 (命名空间, 名字)，
  没有的抛 KeyError，免得拼错的名字悄悄变成 None）；模板按第 2.6 节的正则和替换规则渲染；
  事件、文本增量、计入的 token、上报的未命中查询、会话变量的赋值都按调用顺序记下来。
- planned()：按节点注册表把一个 DSL 节点包成 PlannedNode，出口和输出声明和引擎里算的一样。
- UnusedModelHub、UnusedRetrieval：纯逻辑节点的测试里占位，被调用就让测试失败。

已有的类和行为 R2 组的执行器测试在用：R1 组可以往这里加引擎测试要的替身，但不要改已有的。

文件末尾是 R1 组加的引擎替身：graph_of、ScriptedExecutor 和几种脚本、RecordingSteps、
engine_harness。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.agent.dsl import (
    DSL_VERSION,
    NODE_SPECS,
    AnyNode,
    ConstValue,
    Graph,
    NodeType,
    Ref,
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
    HistoryTurn,
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    PlannedNode,
    RunCancelledError,
    RunMeta,
    RuntimeModelHub,
    RuntimeRetrieval,
    StepUsage,
)
from app.runtime.engine.events import EventModel, RunEventName
from app.runtime.enums import RunErrorCode

if TYPE_CHECKING:
    from app.core.redis import RunEventStream
    from app.runtime.engine.execution import ExecutionLimits, RunExecution, RunResult
    from app.runtime.engine.steps import StepRecord

# 和 app/agent/dsl/template.py 的 PLACEHOLDER_RE 同一条正则（第 2.6 节）；替身不依赖 A1 的实现
_PLACEHOLDER = re.compile(r"\{\{#([a-z][a-z0-9_]{0,31})\.([a-z][a-z0-9_]{0,63})#\}\}")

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

    async def resume(self, node: PlannedNode, ctx: NodeContext, resolution: Any) -> NodeOutcome:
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
) -> EngineHarness:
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
        executors=executor_lookup(executor),
    )
    return EngineHarness(RunExecution(spec, services), steps, stream, executor)
