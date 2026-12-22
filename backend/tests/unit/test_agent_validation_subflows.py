"""子流程节点、智能体工具的资源校验（docs/design/agent-v1.md 第 13.3、28.1、28.4 节）。

目标用 FakeAgentLookup 登记，授权行用 InMemoryIamStore，ResourceChecker 不连数据库：

- 调用点逐项查：目标就是自己 CALL_CYCLE；不存在、已删除、id 不合法 SUBFLOW_NOT_FOUND；
  查使用权时看不到也是 SUBFLOW_NOT_FOUND，没有 use SUBFLOW_NOT_USABLE；没发布过
  SUBFLOW_NOT_PUBLISHED。前一项不过就不往下查；
- 保存草稿时只查自己、存在和发布：不查使用权，也不查目标的内容（输入输出、能否暂停、调用链），
  免得凭一个看不到的 id 探出目标的输入名；
- 目标能暂停（人工输入、要确认的操作）SUBFLOW_PAUSE_UNSUPPORTED，智能体工具同样查；
- 子流程的输入：必填的没给、空常量 SUBFLOW_INPUT_MISSING；目标没有的 FIELD_INVALID；
  类型不符引用 REF_TYPE_MISMATCH、常量 FIELD_INVALID；有默认值的必填输入不算缺；
- 输出：output_fields 的名字、类型、顺序和目标不一致 SUBFLOW_OUTPUTS_CHANGED；
- 智能体工具的取值：函数名、目标必填与重复；配了智能体工具要模型能调函数，函数合计不超过 64；
- 图里没有调用点时一次都不查；同一个检查器里目标只查一次。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.agent.dsl import (
    Graph,
    SnapshotBinding,
    SnapshotBindingOperation,
    SnapshotResources,
    default_graph,
    limit_bounds,
)
from app.agent.enums import AgentKind
from app.agent.validation import Issue, IssueCode, validate_draft
from app.agent.validation.resources import ResourceChecker
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord
from app.iam.principal import Principal
from app.iam.resources import BoundResources
from app.model_hub.domain import ModelCapability
from tests.helpers.agent_app import CHAT_MODEL, FakeTargets, install_fake_targets
from tests.helpers.agent_lookup_fakes import FakeAgentLookup
from tests.helpers.agent_seed import make_snapshot
from tests.helpers.iam_memory_store import InMemoryIamStore
from tests.helpers.toolhub_fakes import FakeToolhub, operation

pytestmark = pytest.mark.unit

SELF_ID = str(uuid.uuid4())
USER = Principal(
    user_id="u_publisher", username="publisher", display_name="发布人", permissions=frozenset()
)
NO_SESSION: Any = object()
TOOLS_MODEL = "mdl_tools"
BOUNDS = limit_bounds(max_node_executions=100, timeout_seconds=300, max_run_tokens=200_000)

# 目标的开始节点：topic 必填，count 可选，lang 必填但有默认值，level 只能是 a、b
TARGET_INPUTS = [
    {"name": "topic", "type": "string", "required": True},
    {"name": "count", "type": "number"},
    {"name": "lang", "type": "string", "required": True, "default": {"value": "zh"}},
    {"name": "level", "type": "string", "options": ["a", "b"]},
]
TARGET_OUTPUTS = [
    {"name": "summary", "value": {"ref": ["start", "topic"]}},
    {"name": "total", "value": {"ref": ["start", "count"]}},
]
MATCHING_FIELDS = [{"name": "summary", "type": "string"}, {"name": "total", "type": "number"}]
TOPIC_REF = {"ref": ["start", "topic"]}


# ---------------------------------------------------------------- 图


def task_target(*extra_nodes: dict[str, Any]) -> Graph:
    """目标：start → end，输入输出见上；extra_nodes 加在图里（不连线，校验时不看目标的结构）。"""
    nodes = [
        {"id": "start", "type": "start", "config": {"inputs": TARGET_INPUTS}},
        {"id": "end", "type": "end", "config": {"outputs": TARGET_OUTPUTS}},
        *extra_nodes,
    ]
    edges = [{"source": "start", "source_handle": "out", "target": "end"}]
    return Graph.model_validate({"dsl_version": 1, "kind": "task", "nodes": nodes, "edges": edges})


def caller(
    agent_id: str,
    *,
    inputs: dict[str, Any] | None = None,
    output_fields: list[dict[str, Any]] | None = None,
) -> Graph:
    """被校验的任务型：start（topic string、count number）→ 子流程 sub → end。"""
    sub = {
        "id": "sub",
        "type": "subflow",
        "config": {
            "agent_id": agent_id,
            "inputs": {"topic": TOPIC_REF} if inputs is None else inputs,
            "output_fields": MATCHING_FIELDS if output_fields is None else output_fields,
        },
    }
    start_inputs = [{"name": "topic", "type": "string"}, {"name": "count", "type": "number"}]
    nodes = [
        {"id": "start", "type": "start", "config": {"inputs": start_inputs}},
        sub,
        {"id": "end", "type": "end", "config": {"outputs": []}},
    ]
    edges = [
        {"source": "start", "source_handle": "out", "target": "sub"},
        {"source": "sub", "source_handle": "out", "target": "end"},
    ]
    return Graph.model_validate({"dsl_version": 1, "kind": "task", "nodes": nodes, "edges": edges})


def with_agent_tools(
    tools: list[dict[str, Any]], *, model: str = TOOLS_MODEL, **config: Any
) -> Graph:
    """默认的对话型草稿，智能体节点选上模型并配上智能体工具。"""
    data = default_graph(AgentKind.CHAT).model_dump(mode="json")
    for node in data["nodes"]:
        if node["type"] == "agent":
            node["config"]["model"]["model_or_route"] = model
            node["config"]["agent_tools"] = tools
            node["config"].update(config)
    return Graph.model_validate(data)


def tool(agent_id: str, name: str = "lookup") -> dict[str, Any]:
    return {"agent_id": agent_id, "name": name, "description": ""}


# ---------------------------------------------------------------- 夹具


@pytest.fixture
def lookup() -> FakeAgentLookup:
    return FakeAgentLookup()


@pytest.fixture
def store() -> InMemoryIamStore:
    return InMemoryIamStore()


@pytest.fixture
def targets(monkeypatch: pytest.MonkeyPatch) -> FakeTargets:
    fake = install_fake_targets(monkeypatch)
    fake.add(CHAT_MODEL)
    fake.add(TOOLS_MODEL, capabilities={ModelCapability.TOOL_CALL})
    return fake


def checker(
    lookup: FakeAgentLookup,
    store: InMemoryIamStore,
    *,
    principal: Principal | None = USER,
    toolhub: FakeToolhub | None = None,
) -> ResourceChecker:
    return ResourceChecker(
        NO_SESSION,
        principal=principal,
        grants=store,
        resources=BoundResources(),
        toolhub=toolhub,
        agent_id=SELF_ID,
        agents=lookup,
    )


async def grant(store: InMemoryIamStore, agent_id: str, level: Level) -> None:
    await store.upsert_resource_grant(
        GrantRecord(
            resource_type=ResourceType.AGENT,
            resource_id=agent_id,
            subject=Subject(SubjectType.USER, USER.user_id),
            level=level,
            granted_by=None,
            granted_at=datetime.now(UTC),
        )
    )


def published(lookup: FakeAgentLookup, graph: Graph | None = None, **kwargs: Any) -> str:
    """发布人自己的、已发布的任务型目标。"""
    agent_id = lookup.add_agent(owner_id=USER.user_id)
    lookup.publish(agent_id, graph or task_target(), **kwargs)
    return agent_id


def summary(issues: list[Issue]) -> list[tuple[IssueCode, str | None, str | None, Any]]:
    return [(issue.code, issue.node_id, issue.path, issue.params) for issue in issues]


async def check(rc: ResourceChecker, graph: Graph, *, with_permissions: bool = True) -> list[Issue]:
    return await rc.check(graph, kind=graph.kind, with_permissions=with_permissions)


# ---------------------------------------------------------------- 调用点逐项查


async def test_graph_without_call_sites_never_asks(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    graph = default_graph(AgentKind.TASK)
    assert await check(checker(lookup, store), graph) == []
    assert lookup.calls == []


async def test_a_matching_subflow_passes(lookup: FakeAgentLookup, store: InMemoryIamStore) -> None:
    target = published(lookup)
    assert await check(checker(lookup, store), caller(target)) == []


async def test_missing_deleted_unpublished_and_self(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    deleted = published(lookup)
    lookup.delete(deleted)
    never = lookup.add_agent(owner_id=USER.user_id)
    cases = [
        (str(uuid.uuid4()), IssueCode.SUBFLOW_NOT_FOUND),
        ("not-a-uuid", IssueCode.SUBFLOW_NOT_FOUND),
        (deleted, IssueCode.SUBFLOW_NOT_FOUND),
        (never, IssueCode.SUBFLOW_NOT_PUBLISHED),
        (SELF_ID, IssueCode.CALL_CYCLE),
        # 大写也是同一个智能体
        (SELF_ID.upper(), IssueCode.CALL_CYCLE),
    ]
    for agent_id, code in cases:
        for with_permissions in (False, True):
            issues = await check(
                checker(lookup, store), caller(agent_id), with_permissions=with_permissions
            )
            # 前一项不过就不往下查：没有输入输出的问题
            assert summary(issues) == [(code, "sub", "/config/agent_id", {"agent_id": agent_id})], (
                agent_id,
                with_permissions,
            )


async def test_use_permission_only_when_asked(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    target = lookup.add_agent(owner_id="u_someone_else")
    lookup.publish(target, task_target())
    graph = caller(target)
    rc = checker(lookup, store)
    # 保存草稿只查存在
    assert await check(rc, graph, with_permissions=False) == []
    hidden = await check(rc, graph)
    assert [issue.code for issue in hidden] == [IssueCode.SUBFLOW_NOT_FOUND]
    await grant(store, target, Level.VIEW)
    viewer = await check(checker(lookup, store), graph)
    assert [issue.code for issue in viewer] == [IssueCode.SUBFLOW_NOT_USABLE]
    await grant(store, target, Level.USE)
    assert await check(checker(lookup, store), graph) == []


async def test_nobody_to_check_for_means_nothing_is_usable(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    target = published(lookup)
    issues = await check(checker(lookup, store, principal=None), caller(target))
    assert [issue.code for issue in issues] == [IssueCode.SUBFLOW_NOT_USABLE]


async def test_targets_are_loaded_once_per_checker(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    first, second = published(lookup), published(lookup)
    data = caller(first).model_dump(mode="json")
    other = {**data["nodes"][1], "id": "sub2"}
    other["config"] = {**other["config"], "agent_id": second}
    data["nodes"].append(other)
    data["edges"].append({"source": "start", "source_handle": "out", "target": "sub2"})
    graph = Graph.model_validate(data)
    rc = checker(lookup, store)
    assert await check(rc, graph) == []
    assert await check(rc, graph, with_permissions=False) == []
    agent_calls = [ids for method, ids in lookup.calls if method == "agents"]
    assert agent_calls == [(first, second)]


async def test_draft_save_does_not_look_into_targets(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    """保存草稿只查存在：缺必填输入、目标能暂停、调用链超深都等到按发布标准查时再报。"""
    hidden = lookup.add_agent(owner_id="u_someone_else")
    lookup.publish(hidden, task_target())
    asks = published(lookup, task_target({"id": "ask", "type": "human_input"}))
    deepest = published(lookup)
    third = published(lookup, subflows={"sub": locked_of(lookup, deepest)})
    deep = published(lookup, subflows={"sub": locked_of(lookup, third)})
    graphs = {
        hidden: [IssueCode.SUBFLOW_NOT_FOUND],
        published(lookup): [IssueCode.SUBFLOW_INPUT_MISSING],
        asks: [IssueCode.SUBFLOW_PAUSE_UNSUPPORTED],
        deep: [IssueCode.CALL_DEPTH_EXCEEDED],
    }
    for target, codes in graphs.items():
        inputs = {} if codes == [IssueCode.SUBFLOW_INPUT_MISSING] else None
        graph = caller(target, inputs=inputs)
        lookup.calls.clear()
        assert await check(checker(lookup, store), graph, with_permissions=False) == [], target
        # 草稿只取一次目标，不往下取调用链
        assert lookup.methods() == ["agents"]
        published_codes = [issue.code for issue in await check(checker(lookup, store), graph)]
        assert published_codes == codes, target


# ---------------------------------------------------------------- 能否暂停


async def test_targets_that_may_pause_are_rejected(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    asks = published(lookup, task_target({"id": "ask", "type": "human_input"}))
    confirm = SnapshotBindingOperation(
        operation="create", function_name="crm__create", requires_confirmation=True
    )
    quiet = SnapshotBindingOperation(
        operation="search", function_name="crm__search", requires_confirmation=False
    )
    confirming = published(lookup, bindings={"b1": SnapshotBinding(operations=[quiet, confirm])})
    calm = published(lookup, bindings={"b1": SnapshotBinding(operations=[quiet])})
    rc = checker(lookup, store)
    for target in (asks, confirming):
        issues = await check(rc, caller(target))
        assert summary(issues) == [
            (IssueCode.SUBFLOW_PAUSE_UNSUPPORTED, "sub", "/config/agent_id", {"agent_id": target})
        ]
    assert await check(rc, caller(calm)) == []


# ---------------------------------------------------------------- 输入输出


async def test_required_inputs(lookup: FakeAgentLookup, store: InMemoryIamStore) -> None:
    target = published(lookup)
    rc = checker(lookup, store)
    missing = [(IssueCode.SUBFLOW_INPUT_MISSING, "sub", "/config/inputs/topic", {"name": "topic"})]
    # lang 有默认值，不给也行
    for inputs in ({}, {"topic": {"value": None}}, {"topic": {"value": "  "}}):
        assert summary(await check(rc, caller(target, inputs=inputs))) == missing, inputs
    assert await check(rc, caller(target, inputs={"topic": {"value": "天气"}})) == []


async def test_input_names_and_types(lookup: FakeAgentLookup, store: InMemoryIamStore) -> None:
    target = published(lookup)
    inputs = {
        "topic": {"ref": ["start", "count"]},
        "count": {"value": "3"},
        "level": {"value": "c"},
        "lang": {"value": "en"},
        "extra": {"value": 1},
        "a/b": {"ref": ["start", "topic"]},
    }
    issues = await check(checker(lookup, store), caller(target, inputs=inputs))
    mismatch = {"ref": "start.count", "expected": "string", "actual": "number"}
    assert summary(issues) == [
        (IssueCode.REF_TYPE_MISMATCH, "sub", "/config/inputs/topic", mismatch),
        (IssueCode.FIELD_INVALID, "sub", "/config/inputs/count", {}),
        (IssueCode.FIELD_INVALID, "sub", "/config/inputs/level", {}),
        (IssueCode.FIELD_INVALID, "sub", "/config/inputs/extra", {}),
        (IssueCode.FIELD_INVALID, "sub", "/config/inputs/a~1b", {}),
    ]


async def test_outputs_must_match_the_target(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    target = published(lookup)
    rc = checker(lookup, store)
    changed = [(IssueCode.SUBFLOW_OUTPUTS_CHANGED, "sub", "/config/output_fields", {})]
    for fields in (
        [],
        list(reversed(MATCHING_FIELDS)),
        [{"name": "summary", "type": "string"}, {"name": "total", "type": "string"}],
        [*MATCHING_FIELDS, {"name": "more", "type": "string"}],
    ):
        assert summary(await check(rc, caller(target, output_fields=fields))) == changed, fields


async def test_chat_targets_take_a_query_and_give_text(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    target = lookup.add_agent(kind=AgentKind.CHAT, owner_id=USER.user_id)
    lookup.publish(target, default_graph(AgentKind.CHAT))
    text = [{"name": "text", "type": "string"}]
    rc = checker(lookup, store)
    good = caller(target, inputs={"query": TOPIC_REF}, output_fields=text)
    assert await check(rc, good) == []
    issues = await check(rc, caller(target, inputs={}, output_fields=MATCHING_FIELDS))
    assert summary(issues) == [
        (IssueCode.SUBFLOW_INPUT_MISSING, "sub", "/config/inputs/query", {"name": "query"}),
        (IssueCode.SUBFLOW_OUTPUTS_CHANGED, "sub", "/config/output_fields", {}),
    ]


# ---------------------------------------------------------------- 智能体工具


async def test_agent_tools_are_call_sites(
    targets: FakeTargets, lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    good = published(lookup)
    asks = published(lookup, task_target({"id": "ask", "type": "human_input"}))
    gone = str(uuid.uuid4())
    graph = with_agent_tools([tool(good, "good"), tool(asks, "asks"), tool(gone, "gone")])
    issues = await check(checker(lookup, store), graph)
    # 模型的使用权不归这里：只看智能体工具的问题
    on_tools = [item for item in issues if (item.path or "").startswith("/config/agent_tools/")]
    assert summary(on_tools) == [
        (
            IssueCode.SUBFLOW_PAUSE_UNSUPPORTED,
            "agent",
            "/config/agent_tools/1/agent_id",
            {"agent_id": asks},
        ),
        (
            IssueCode.SUBFLOW_NOT_FOUND,
            "agent",
            "/config/agent_tools/2/agent_id",
            {"agent_id": gone},
        ),
    ]


async def test_agent_tool_values_are_reported_on_draft_save(
    targets: FakeTargets, lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    good = published(lookup)
    tools = [
        tool(good, ""),
        tool(good, "Bad"),
        tool(str(uuid.uuid4()), "a__b"),
        tool(str(uuid.uuid4()), "lookup"),
        tool(str(uuid.uuid4()), "lookup"),
        tool("  ", "blank_target"),
    ]
    issues = await validate_draft(
        with_agent_tools(tools),
        kind=AgentKind.CHAT,
        bounds=BOUNDS,
        resources=checker(lookup, store),
    )
    values = [
        (issue.code, issue.path, issue.params)
        for issue in issues
        if issue.code not in {IssueCode.SUBFLOW_NOT_FOUND}
    ]
    assert values == [
        (IssueCode.FIELD_REQUIRED, "/config/agent_tools/0/name", {}),
        (IssueCode.FIELD_INVALID, "/config/agent_tools/1/name", {}),
        (IssueCode.FIELD_INVALID, "/config/agent_tools/1/agent_id", {}),
        (IssueCode.FIELD_INVALID, "/config/agent_tools/2/name", {}),
        (IssueCode.NAME_DUPLICATE, "/config/agent_tools/4/name", {"name": "lookup"}),
        (IssueCode.FIELD_REQUIRED, "/config/agent_tools/5/agent_id", {}),
    ]


async def test_agent_tools_need_a_model_that_calls_functions(
    targets: FakeTargets, lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    good = published(lookup)
    graph = with_agent_tools([tool(good)], model=CHAT_MODEL)
    issues = await check(checker(lookup, store), graph, with_permissions=False)
    assert [(issue.code, issue.params.get("capability")) for issue in issues] == [
        (IssueCode.MODEL_CAPABILITY_MISSING, "tool_call")
    ]


async def test_agent_tools_count_toward_the_function_limit(
    targets: FakeTargets, lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    ops = tuple(operation("b1", f"op{index}") for index in range(60))
    toolhub = FakeToolhub(bindings={"b1": ops})
    tools = [tool(published(lookup), f"agent_{index}") for index in range(5)]
    graph = with_agent_tools(tools, tool_binding_ids=["b1"])
    issues = await check(checker(lookup, store, toolhub=toolhub), graph, with_permissions=False)
    assert summary(issues) == [
        (
            IssueCode.TOOL_FUNCTIONS_TOO_MANY,
            "agent",
            "/config/tool_binding_ids",
            {"max": 64, "count": 65},
        )
    ]


# ---------------------------------------------------------------- 调用链


async def test_chain_issues_land_on_the_call_site(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    deepest = lookup.add_agent(owner_id=USER.user_id)
    third = lookup.add_agent(owner_id=USER.user_id)
    second = lookup.add_agent(owner_id=USER.user_id)
    deep_version = lookup.publish(deepest, task_target())
    third_version = lookup.publish(third, task_target(), subflows={"sub": deep_version})
    lookup.publish(second, task_target(), subflows={"sub": third_version})
    issues = await check(checker(lookup, store), caller(second))
    params = {"agent_id": second, "max": 2}
    assert summary(issues) == [(IssueCode.CALL_DEPTH_EXCEEDED, "sub", "/config/agent_id", params)]


# ---------------------------------------------------------------- 快照


async def test_snapshot_locks_the_current_versions(
    targets: FakeTargets, lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    first = published(lookup)
    second = published(lookup)
    graph = with_agent_tools([tool(first.upper(), "first"), tool(second, "second")])
    rc = checker(lookup, store)
    assert await check(rc, graph, with_permissions=False) == []
    subflows = await rc.snapshot_subflows(graph)
    # 校验时取过的目标不再查
    assert lookup.methods() == ["agents"]
    current = {key: str(head.current_version_id) for key, head in lookup.heads.items()}
    assert subflows == {
        f"agent/{first.upper()}": current[first],
        f"agent/{second}": current[second],
    }
    resources = await rc.snapshot_resources(graph)
    assert resources.agents == [first, second]


async def test_rollback_checks_the_locked_versions(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    """回滚按快照里锁定的版本核对：目标后来改了输出不影响；锁定的版本不属于目标按找不到报。"""
    target = published(lookup)
    graph = caller(target)
    rc = checker(lookup, store)
    locked = await rc.snapshot_subflows(graph)
    changed = TARGET_OUTPUTS[:1]
    newer = task_target()
    newer_data = newer.model_dump(mode="json")
    newer_data["nodes"][1]["config"]["outputs"] = changed
    lookup.publish(target, Graph.model_validate(newer_data))
    snapshot = make_snapshot(graph, published_by=USER.user_id).model_copy(
        update={"subflows": locked}
    )
    fresh = checker(lookup, store)
    assert await fresh.check_version(snapshot) == []
    now = await check(checker(lookup, store), graph)
    assert [issue.code for issue in now] == [IssueCode.SUBFLOW_OUTPUTS_CHANGED]
    other = published(lookup)
    wrong = snapshot.model_copy(update={"subflows": {"sub": locked_of(lookup, other)}})
    issues = await checker(lookup, store).check_version(wrong)
    assert [issue.code for issue in issues] == [IssueCode.SUBFLOW_NOT_FOUND]


def locked_of(lookup: FakeAgentLookup, agent_id: str) -> str:
    return str(lookup.heads[agent_id].current_version_id)


# ---------------------------------------------------------------- 运行时复查


async def test_recheck_without_agents_never_asks(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    snapshot = make_snapshot(default_graph(AgentKind.TASK), published_by=USER.user_id)
    assert await checker(lookup, store).recheck(snapshot) == []
    assert lookup.calls == []


async def test_recheck_agents_and_locked_versions(
    lookup: FakeAgentLookup, store: InMemoryIamStore
) -> None:
    kept, gone = published(lookup), published(lookup)
    foreign = lookup.add_agent(owner_id="u_someone_else")
    lookup.publish(foreign, task_target())
    await grant(store, foreign, Level.VIEW)
    lookup.delete(gone)
    missing_version = str(uuid.uuid4())
    resources = SnapshotResources(agents=[kept, gone, foreign])
    snapshot = make_snapshot(caller(kept), published_by=USER.user_id, resources=resources)
    subflows = {"sub": locked_of(lookup, kept), f"agent/{gone}": missing_version}
    issues = await checker(lookup, store).recheck(
        snapshot.model_copy(update={"subflows": subflows})
    )
    assert summary(issues) == [
        (IssueCode.SUBFLOW_NOT_FOUND, None, None, {"agent_id": gone}),
        (IssueCode.SUBFLOW_NOT_USABLE, None, None, {"agent_id": foreign}),
        (IssueCode.SUBFLOW_NOT_FOUND, "agent", None, {"version_id": missing_version}),
    ]
    # 一次取智能体，一次取版本属于谁
    assert lookup.methods() == ["refs", "version_agents"]
    nobody = await checker(lookup, store, principal=None).recheck(snapshot)
    assert [issue.code for issue in nobody] == [
        IssueCode.SUBFLOW_NOT_USABLE,
        IssueCode.SUBFLOW_NOT_FOUND,
        IssueCode.SUBFLOW_NOT_USABLE,
    ]
