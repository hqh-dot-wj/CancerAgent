"""结构校验（docs/design/agent-v1.md 第 13.1 节）：每个问题码至少一个用例，以及分步和排序。

第 7 步取值的各项规则在 test_agent_validation_values.py，错误策略的在
test_agent_validation_policy.py，容器的规则在 test_agent_validation_containers.py；
整图的样例在 test_agent_dsl_fixtures.py。
"""

from __future__ import annotations

import dataclasses
import itertools
from collections.abc import Callable
from typing import Any

import pytest

import app.agent.dsl.nodes as dsl_nodes
from app.agent.dsl import NODE_SPECS, Graph, NodeType, limit_bounds
from app.agent.enums import AgentKind
from app.agent.validation import Issue, IssueCode, IssueEdge, IssueLevel, make_issue, structure
from app.agent.validation.ordering import sort_issues
from app.agent.validation.structure import check_structure

pytestmark = pytest.mark.unit

CHAT_BOUNDS = limit_bounds(max_node_executions=100, timeout_seconds=300, max_run_tokens=200_000)
TASK_BOUNDS = limit_bounds(max_node_executions=500, timeout_seconds=1200, max_run_tokens=1_000_000)
MODEL = {"model_or_route": "@default/chat"}

Found = tuple[str, str | None, str | None]


def link(source: str, target: str, handle: str = "out") -> dict[str, str]:
    return {"source": source, "source_handle": handle, "target": target}


def make(
    kind: str, nodes: list[dict[str, Any]], edges: list[dict[str, str]], **extra: Any
) -> Graph:
    graph = {"dsl_version": 1, "kind": kind, "nodes": nodes, "edges": edges, **extra}
    return Graph.model_validate(graph)


def chain(
    kind: str,
    nodes: list[dict[str, Any]],
    extra_edges: list[dict[str, str]] | None = None,
    **extra: Any,
) -> Graph:
    """节点依次用 out 相连，再加上 extra_edges。"""
    edges = [link(first["id"], second["id"]) for first, second in itertools.pairwise(nodes)]
    return make(kind, nodes, [*edges, *(extra_edges or [])], **extra)


START: dict[str, Any] = {"id": "start", "type": "start"}
ANSWER: dict[str, Any] = {"id": "answer", "type": "answer", "config": {"text": "{{#agent.text#}}"}}
END: dict[str, Any] = {
    "id": "end",
    "type": "end",
    "config": {"outputs": [{"name": "text", "value": {"ref": ["agent", "text"]}}]},
}


def agent(node_id: str = "agent", error_policy: dict[str, Any] | None = None, **config: Any):
    node: dict[str, Any] = {
        "id": node_id,
        "type": "agent",
        "config": {"model": MODEL, "query": "{{#start.query#}}", **config},
    }
    if error_policy is not None:
        node["error_policy"] = error_policy
    return node


def tpl(node_id: str, **extra: Any) -> dict[str, Any]:
    return {"id": node_id, "type": "template", "config": {"template": "x"}, **extra}


def llm(node_id: str = "llm", **config: Any) -> dict[str, Any]:
    return {"id": node_id, "type": "llm", "config": {"model": MODEL, "prompt": "x", **config}}


def if_else(node_id: str, *case_ids: str) -> dict[str, Any]:
    row = {"left": {"ref": ["start", "query"]}, "op": "not_empty"}
    cases = [{"id": case_id, "condition": {"items": [row]}} for case_id in case_ids]
    return {"id": node_id, "type": "if_else", "config": {"cases": cases}}


def classifier(node_id: str, *class_ids: str) -> dict[str, Any]:
    classes = [{"id": class_id, "name": class_id} for class_id in class_ids]
    config = {"model": MODEL, "query": "{{#start.query#}}", "classes": classes}
    return {"id": node_id, "type": "question_classifier", "config": config}


def chat_ok(*middle: dict[str, Any], extra_edges: list[dict[str, str]] | None = None, **extra: Any):
    return chain("chat", [START, *middle, ANSWER], extra_edges, **extra)


def in_loop(inner: dict[str, Any], *extra_edges: dict[str, str]) -> Graph:
    """start → loop_1 → agent → answer，inner 放进 loop_1，由 body 连过去。"""
    loop = {"id": "loop_1", "type": "loop"}
    nodes = [START, loop, {**inner, "parent_id": "loop_1"}, agent(), ANSWER]
    edges = [
        link("start", "loop_1"),
        link("loop_1", inner["id"], "body"),
        link("loop_1", "agent"),
        link("agent", "answer"),
    ]
    return make("chat", nodes, [*edges, *extra_edges])


def check(graph: Graph) -> list[Issue]:
    bounds = CHAT_BOUNDS if graph.kind == AgentKind.CHAT else TASK_BOUNDS
    return check_structure(graph, graph.kind, bounds)


def found(graph: Graph) -> list[Found]:
    return [(item.code.value, item.node_id, item.path) for item in check(graph)]


# ---------------------------------------------------------------- 每个问题码


def _unavailable_llm(monkeypatch: pytest.MonkeyPatch) -> Graph:
    monkeypatch.setattr(dsl_nodes, "CURRENT_MILESTONE", "M3")
    later = dataclasses.replace(NODE_SPECS[NodeType.LLM], milestone="M4")
    monkeypatch.setattr(structure, "NODE_SPECS", {**NODE_SPECS, NodeType.LLM: later})
    return chat_ok(llm())


def _bindings_before_m2_3(monkeypatch: pytest.MonkeyPatch) -> Graph:
    """智能体节点选工具从 M2.3 起可用：退回 M2.2 时报还没开放。"""
    monkeypatch.setattr(dsl_nodes, "CURRENT_MILESTONE", "M2.2")
    return chat_ok(agent(tool_binding_ids=["tb_1"]))


Case = tuple[Callable[[pytest.MonkeyPatch], Graph], list[Found]]
CODE_CASES: dict[IssueCode, Case] = {
    IssueCode.START_MISSING: (
        lambda _: chain("chat", [agent(), ANSWER]),
        [("START_MISSING", None, None)],
    ),
    # 开始节点的 id 固定为 start，两个开始节点 id 必然重复，保存草稿时已按 NODE_ID_DUPLICATE
    # 拒绝；这里验证的是结构校验本身不依赖 id 唯一
    IssueCode.START_DUPLICATE: (
        lambda _: make(
            "chat",
            [START, START, agent(), ANSWER],
            [link("start", "agent"), link("agent", "answer")],
        ),
        [("START_DUPLICATE", None, None)],
    ),
    IssueCode.NODE_TYPE_UNAVAILABLE: (_unavailable_llm, [("NODE_TYPE_UNAVAILABLE", "llm", None)]),
    IssueCode.FEATURE_UNAVAILABLE: (
        _bindings_before_m2_3,
        [("FEATURE_UNAVAILABLE", "agent", "/config/tool_binding_ids")],
    ),
    IssueCode.KIND_NODE_MISMATCH: (
        lambda _: chain("task", [START, agent(), ANSWER, END]),
        [("KIND_NODE_MISMATCH", "answer", None)],
    ),
    IssueCode.EDGE_DANGLING: (
        lambda _: chat_ok(agent(), extra_edges=[link("agent", "ghost")]),
        [("EDGE_DANGLING", "agent", None)],
    ),
    IssueCode.HANDLE_UNKNOWN: (
        lambda _: chat_ok(agent(), extra_edges=[link("agent", "answer", "else")]),
        [("HANDLE_UNKNOWN", "agent", None)],
    ),
    IssueCode.CONTAINER_EDGE_CROSSING: (
        lambda _: in_loop(tpl("inner"), link("inner", "answer")),
        [("CONTAINER_EDGE_CROSSING", "inner", None)],
    ),
    IssueCode.CONTAINER_NODE_FORBIDDEN: (
        lambda _: in_loop({**ANSWER, "id": "reply"}),
        [("CONTAINER_NODE_FORBIDDEN", "reply", "/parent_id")],
    ),
    IssueCode.NODE_UNREACHABLE: (
        lambda _: make(
            "chat",
            [START, agent(), tpl("orphan"), ANSWER],
            [link("start", "agent"), link("agent", "answer"), link("orphan", "answer")],
        ),
        [("NODE_UNREACHABLE", "orphan", None)],
    ),
    IssueCode.PATH_NOT_TERMINATED: (
        lambda _: make(
            "chat",
            [START, agent(), tpl("dead"), ANSWER],
            [link("start", "agent"), link("agent", "answer"), link("agent", "dead")],
        ),
        [("PATH_NOT_TERMINATED", "dead", None)],
    ),
    IssueCode.CYCLE: (
        lambda _: make(
            "chat",
            [START, agent(), tpl("loop"), ANSWER],
            [
                link("start", "agent"),
                link("agent", "loop"),
                link("loop", "agent"),
                link("agent", "answer"),
            ],
        ),
        [("CYCLE", "agent", None), ("CYCLE", "loop", None)],
    ),
    IssueCode.OUTLET_UNCONNECTED: (
        lambda _: make(
            "chat",
            [START, if_else("if_1", "yes", "no"), agent(), ANSWER],
            [link("start", "if_1"), link("if_1", "agent", "yes"), link("agent", "answer")],
        ),
        [("OUTLET_UNCONNECTED", "if_1", None)],
    ),
    IssueCode.FIELD_REQUIRED: (
        lambda _: chat_ok(agent(model={"model_or_route": None})),
        [("FIELD_REQUIRED", "agent", "/config/model/model_or_route")],
    ),
    IssueCode.FIELD_INVALID: (
        lambda _: chat_ok(agent(), tpl("conv")),
        [("FIELD_INVALID", "conv", "/id")],
    ),
    IssueCode.NAME_DUPLICATE: (
        lambda _: chain(
            "chat",
            [
                {
                    "id": "start",
                    "type": "start",
                    "config": {"inputs": [{"name": "a"}, {"name": "a"}]},
                },
                agent(),
                ANSWER,
            ],
        ),
        [("NAME_DUPLICATE", "start", "/config/inputs/1/name")],
    ),
    IssueCode.HANDLE_RESERVED: (
        lambda _: make(
            "chat",
            [START, if_else("if_1", "out"), agent(), ANSWER],
            [link("start", "if_1"), link("if_1", "agent", "out"), link("agent", "answer")],
        ),
        [("HANDLE_RESERVED", "if_1", "/config/cases/0/id")],
    ),
}
# report.py 里 IssueCode 的「结构」「配置」两段，从 START_MISSING 到 HANDLE_RESERVED：
# 按枚举顺序截取，两段里新加的码没有用例时这里就会失败
_ALL_CODES = list(IssueCode)
_FIRST = _ALL_CODES.index(IssueCode.START_MISSING)
_LAST = _ALL_CODES.index(IssueCode.HANDLE_RESERVED)
STRUCTURE_CODES = frozenset(_ALL_CODES[_FIRST : _LAST + 1])


def test_every_structure_code_has_a_case() -> None:
    # 截取的范围没把保存时拒绝的、引用的码带进来
    assert not STRUCTURE_CODES & {IssueCode.GRAPH_TOO_LARGE, IssueCode.REF_NOT_FOUND}
    assert set(CODE_CASES) == STRUCTURE_CODES


@pytest.mark.parametrize("code", list(CODE_CASES), ids=lambda code: code.value)
def test_each_code(code: IssueCode, monkeypatch: pytest.MonkeyPatch) -> None:
    build, expected = CODE_CASES[code]
    assert found(build(monkeypatch)) == expected


def test_valid_graphs_have_no_issues() -> None:
    assert check(chat_ok(agent())) == []
    assert check(chain("task", [START, agent(), END])) == []


def test_levels_and_params() -> None:
    graph = make(
        "chat",
        [START, classifier("cls", "a", "b"), agent(), ANSWER],
        [link("start", "cls"), link("cls", "agent", "a"), link("agent", "answer")],
    )
    [issue] = check(graph)
    assert (issue.code, issue.level, issue.params) == (
        IssueCode.OUTLET_UNCONNECTED,
        IssueLevel.WARNING,
        {"handle": "b"},
    )
    [missing] = check(chat_ok(agent(model={"model_or_route": None})))
    assert (missing.level, missing.params) == (IssueLevel.ERROR, {})


# ---------------------------------------------------------------- 1 节点


def test_terminal_nodes() -> None:
    """一个终点都没有报整张图的 PATH_NOT_TERMINATED；任务型多出来的结束节点报 FIELD_INVALID。"""
    assert found(chain("chat", [START, agent()])) == [("PATH_NOT_TERMINATED", None, None)]
    assert found(chain("task", [START, agent()])) == [("PATH_NOT_TERMINATED", None, None)]
    two_ends = make(
        "task",
        [START, agent(), END, {**END, "id": "end_2"}],
        [link("start", "agent"), link("agent", "end"), link("agent", "end_2")],
    )
    assert found(two_ends) == [("FIELD_INVALID", "end_2", None)]
    many_answers = make(
        "chat",
        [START, agent(), ANSWER, {**ANSWER, "id": "answer_2"}],
        [link("start", "agent"), link("agent", "answer"), link("agent", "answer_2")],
    )
    assert found(many_answers) == []


def test_reserved_node_ids() -> None:
    """sys、conv 不能当节点 id；start 只给开始节点用（开始节点的 id 由 schema 固定）。"""
    assert found(chat_ok(agent(), tpl("sys"))) == [("FIELD_INVALID", "sys", "/id")]
    no_start = chain("task", [tpl("start"), agent(), END])
    assert found(no_start) == [("START_MISSING", None, None), ("FIELD_INVALID", "start", "/id")]


def test_kind_mismatch_is_reported_per_node() -> None:
    assigner = {"id": "var_1", "type": "variable_assigner"}
    task = chain("task", [START, agent(), ANSWER, assigner, END])
    assert found(task) == [
        ("KIND_NODE_MISMATCH", "answer", None),
        ("KIND_NODE_MISMATCH", "var_1", None),
    ]
    chat = chain("chat", [START, agent(), END])
    assert found(chat) == [("PATH_NOT_TERMINATED", None, None), ("KIND_NODE_MISMATCH", "end", None)]


def policy_nodes() -> list[dict[str, Any]]:
    """三种错误策略各一个节点：终止、出错后输出默认值、重试后走失败分支。"""
    return [
        agent(error_policy={"on_error": "terminate"}),
        {**llm(), "error_policy": {"on_error": "default", "default_output": {"text": "-"}}},
        {
            "id": "kb",
            "type": "knowledge_retrieval",
            "config": {"query": "x", "kb_ids": ["kb_1"]},
            "error_policy": {"retry": {}, "on_error": "fail_branch"},
        },
    ]


def test_error_policy_before_m2_4(monkeypatch: pytest.MonkeyPatch) -> None:
    """M2.4 之前只接受 on_error = terminate 且不带 retry；不支持错误策略的节点不能填。"""
    monkeypatch.setattr(dsl_nodes, "CURRENT_MILESTONE", "M2.3")
    graph = chat_ok(*policy_nodes(), tpl("tpl_1", error_policy={"on_error": "terminate"}))
    issues = check(graph)
    assert [(item.code.value, item.node_id, item.path, item.params) for item in issues] == [
        ("FEATURE_UNAVAILABLE", "llm", "/error_policy/on_error", {"feature": "error_default"}),
        ("FEATURE_UNAVAILABLE", "kb", "/error_policy/on_error", {"feature": "error_fail_branch"}),
        ("FEATURE_UNAVAILABLE", "kb", "/error_policy/retry", {"feature": "error_retry"}),
        ("FIELD_INVALID", "tpl_1", "/error_policy", {}),
    ]


def test_error_policy_in_m2_4() -> None:
    """重试、默认值、失败分支都能用了；不支持错误策略的节点（含容器）照旧在第 1 步报。"""
    loop = {"id": "loop_1", "type": "loop", "error_policy": {"on_error": "terminate"}}
    graph = chat_ok(*policy_nodes(), tpl("tpl_1", error_policy={"on_error": "terminate"}), loop)
    assert found(graph) == [
        ("FIELD_INVALID", "tpl_1", "/error_policy"),
        ("FIELD_INVALID", "loop_1", "/error_policy"),
    ]
    # 选了失败分支的节点多一个 error 出口，没连线和别的出口一样给 warning
    assert found(chat_ok(*policy_nodes())) == [("OUTLET_UNCONNECTED", "kb", None)]
    error_edge = [link("kb", "answer", "error")]
    assert check(chat_ok(*policy_nodes(), extra_edges=error_edge)) == []


def test_tool_bindings_open_in_m2_3(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dsl_nodes, "CURRENT_MILESTONE", "M2.3")
    graph = chat_ok(agent(error_policy={"retry": {}}, tool_binding_ids=["tb_1"]))
    assert found(graph) == [("FEATURE_UNAVAILABLE", "agent", "/error_policy/retry")]


def test_retry_bounds_apply_once_retry_is_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dsl_nodes, "CURRENT_MILESTONE", "M2.4")
    graph = chat_ok(agent(error_policy={"retry": {"max_retries": 0, "interval_ms": 50}}))
    assert found(graph) == [
        ("FIELD_INVALID", "agent", "/error_policy/retry/interval_ms"),
        ("FIELD_INVALID", "agent", "/error_policy/retry/max_retries"),
    ]
    assert (
        check(chat_ok(agent(error_policy={"retry": {"max_retries": 1, "interval_ms": 100}}))) == []
    )


def test_outlet_ids_of_cases_and_classes() -> None:
    graph = make(
        "chat",
        [
            START,
            if_else("if_1", "a", "a", "else"),
            classifier("cls", "error", "b", "b"),
            agent(),
            ANSWER,
        ],
        [
            link("start", "if_1"),
            link("if_1", "cls", "a"),
            link("cls", "agent", "b"),
            link("agent", "answer"),
        ],
    )
    issues = check(graph)
    assert [(item.code.value, item.node_id, item.path, item.params) for item in issues] == [
        ("NAME_DUPLICATE", "if_1", "/config/cases/1/id", {"name": "a"}),
        ("HANDLE_RESERVED", "if_1", "/config/cases/2/id", {"name": "else"}),
        ("HANDLE_RESERVED", "cls", "/config/classes/0/id", {"name": "error"}),
        ("NAME_DUPLICATE", "cls", "/config/classes/2/id", {"name": "b"}),
    ]


def test_classifier_needs_two_classes() -> None:
    """类别就是出口：个数在第 1 步查，没有类别时不会先被「走不到回复」盖住。"""
    none = chain("chat", [START, classifier("cls"), ANSWER])
    assert found(none) == [("FIELD_REQUIRED", "cls", "/config/classes")]
    one = make(
        "chat",
        [START, classifier("cls", "a"), ANSWER],
        [link("start", "cls"), link("cls", "answer", "a")],
    )
    assert found(one) == [("FIELD_INVALID", "cls", "/config/classes")]
    two = make(
        "chat",
        [START, classifier("cls", "a", "b"), ANSWER],
        [link("start", "cls"), link("cls", "answer", "a"), link("cls", "answer", "b")],
    )
    assert found(two) == []


# ---------------------------------------------------------------- 2 连线、3 容器


def test_dangling_edges_point_at_the_existing_end() -> None:
    edges = [link("ghost", "agent"), link("agent", "nowhere"), link("ghost", "nowhere")]
    issues = check(chat_ok(agent(), extra_edges=edges))
    assert [(item.code.value, item.node_id) for item in issues] == [
        ("EDGE_DANGLING", None),
        ("EDGE_DANGLING", "agent"),
        ("EDGE_DANGLING", "agent"),
    ]
    assert issues[0].edge == IssueEdge(source="ghost", source_handle="out", target="nowhere")
    assert issues[1].edge == IssueEdge(source="ghost", source_handle="out", target="agent")


def test_unknown_handle_names_the_handle_and_edge() -> None:
    [issue] = check(chat_ok(agent(), extra_edges=[link("agent", "answer", "else")]))
    assert issue.params == {"handle": "else"}
    assert issue.edge == IssueEdge(source="agent", source_handle="else", target="answer")


def test_edge_errors_stop_the_later_steps() -> None:
    graph = chat_ok(agent(model={"model_or_route": None}), extra_edges=[link("agent", "ghost")])
    assert found(graph) == [("EDGE_DANGLING", "agent", None)]


def test_parent_id_before_m2_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dsl_nodes, "CURRENT_MILESTONE", "M2.3")
    [issue] = check(chat_ok(agent(), tpl("inner", parent_id="loop_1")))
    assert (issue.code, issue.node_id, issue.path, issue.params) == (
        IssueCode.FEATURE_UNAVAILABLE,
        "inner",
        "/parent_id",
        {"feature": "container"},
    )


def test_parent_id_must_point_at_a_container() -> None:
    """M2.4 起按容器的规则查：指向的节点不存在报 FIELD_INVALID，这个节点按主图上的算。"""
    assert found(chat_ok(agent(), tpl("inner", parent_id="loop_1"))) == [
        ("FIELD_INVALID", "inner", "/parent_id")
    ]
    assert found(in_loop(tpl("inner"))) == []


# ---------------------------------------------------------------- 4 无环、5 可达、6 出口


def test_cycle_reports_the_nodes_on_it_only() -> None:
    graph = make(
        "chat",
        [START, tpl("tpl_a"), tpl("tpl_b"), ANSWER],
        [
            link("start", "tpl_a"),
            link("tpl_a", "tpl_b"),
            link("tpl_b", "tpl_a"),
            link("tpl_b", "answer"),
        ],
    )
    assert found(graph) == [("CYCLE", "tpl_a", None), ("CYCLE", "tpl_b", None)]


def test_self_loop_is_a_cycle() -> None:
    assert found(chat_ok(agent(), extra_edges=[link("agent", "agent")])) == [
        ("CYCLE", "agent", None)
    ]


def test_unreachable_nodes_are_not_also_reported_as_unterminated() -> None:
    graph = make(
        "chat",
        [START, agent(), tpl("island"), ANSWER],
        [link("start", "agent"), link("agent", "answer")],
    )
    assert found(graph) == [("NODE_UNREACHABLE", "island", None)]


def test_outlets_that_may_stay_unconnected() -> None:
    """条件分支的 else、回复节点的 out 不接是常见写法，不报。"""
    graph = make(
        "chat",
        [START, if_else("if_1", "yes"), agent(), ANSWER],
        [link("start", "if_1"), link("if_1", "agent", "yes"), link("agent", "answer")],
    )
    assert check(graph) == []


def test_warnings_do_not_stop_the_value_checks() -> None:
    graph = make(
        "chat",
        [START, classifier("cls", "a", "b"), agent(model={"model_or_route": None}), ANSWER],
        [link("start", "cls"), link("cls", "agent", "a"), link("agent", "answer")],
    )
    assert found(graph) == [
        ("OUTLET_UNCONNECTED", "cls", None),
        ("FIELD_REQUIRED", "agent", "/config/model/model_or_route"),
    ]


# ---------------------------------------------------------------- 7 图上的 limits


def test_graph_limits_follow_the_bounds_passed_in() -> None:
    limits = {"max_node_executions": 0, "timeout_seconds": 600, "max_run_tokens": 400_001}
    assert found(chat_ok(agent(), limits=limits)) == [
        ("FIELD_INVALID", None, "/limits/max_node_executions"),
        ("FIELD_INVALID", None, "/limits/max_run_tokens"),
    ]
    at_max = {"max_node_executions": 1000, "timeout_seconds": 2400, "max_run_tokens": 2_000_000}
    assert check(chain("task", [START, agent(), END], limits=at_max)) == []
    assert found(chat_ok(agent(), limits={"max_node_executions": 1000})) == [
        ("FIELD_INVALID", None, "/limits/max_node_executions")
    ]


# ---------------------------------------------------------------- 排序


def test_issues_are_sorted_graph_first_then_node_order_then_path() -> None:
    graph = chat_ok(agent(), tpl("tpl_1"))
    issues = [
        make_issue(IssueCode.FIELD_INVALID, node_id="tpl_1", path="/config/items/10"),
        make_issue(IssueCode.FIELD_INVALID, node_id="agent", path="/config/query"),
        make_issue(IssueCode.FIELD_INVALID, node_id="tpl_1", path="/config/items/2/value"),
        make_issue(IssueCode.FIELD_REQUIRED, node_id="tpl_1", path="/config/items/2/value"),
        make_issue(IssueCode.FIELD_INVALID, node_id="tpl_1", path="/config"),
        make_issue(IssueCode.FIELD_INVALID, node_id="ghost"),
        make_issue(IssueCode.START_MISSING),
        make_issue(IssueCode.FIELD_INVALID, node_id="agent"),
    ]
    ordered = [(item.code.value, item.node_id, item.path) for item in sort_issues(graph, issues)]
    assert ordered == [
        ("FIELD_INVALID", "ghost", None),
        ("START_MISSING", None, None),
        ("FIELD_INVALID", "agent", None),
        ("FIELD_INVALID", "agent", "/config/query"),
        ("FIELD_INVALID", "tpl_1", "/config"),
        ("FIELD_INVALID", "tpl_1", "/config/items/2/value"),
        ("FIELD_REQUIRED", "tpl_1", "/config/items/2/value"),
        ("FIELD_INVALID", "tpl_1", "/config/items/10"),
    ]


def test_results_are_stable() -> None:
    graph = make(
        "chat",
        [START, if_else("if_1", "a", "a"), tpl("conv"), classifier("cls", "out"), ANSWER],
        [link("start", "if_1")],
    )
    assert check(graph) == check(graph)
