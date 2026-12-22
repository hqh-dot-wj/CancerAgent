"""每个节点能用的变量（docs/design/agent-v1.md 第 2.5、2.8、13.2 节）。

整图的样例在 test_agent_dsl_fixtures.py。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import Graph, VarType
from app.agent.dsl.scope import (
    ScopeVariable,
    available_variables,
    graph_links,
    graph_variables,
    nodes_by_id,
    reachable,
)
from app.agent.enums import AgentKind

pytestmark = pytest.mark.unit

SYS_NAMES = [
    "sys.user_id",
    "sys.user_name",
    "sys.department_names",
    "sys.agent_id",
    "sys.run_id",
    "sys.conversation_id",
    "sys.today",
    "sys.now",
]
CHAT_START = ["start.query", "start.files"]


def link(source: str, target: str, handle: str = "out") -> dict[str, str]:
    return {"source": source, "source_handle": handle, "target": target}


def tpl(node_id: str, text: str = "x", **extra: Any) -> dict[str, Any]:
    return {"id": node_id, "type": "template", "config": {"template": text}, **extra}


def make(
    kind: str,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, str]] | None = None,
    conversation_variables: list[dict[str, Any]] | None = None,
) -> Graph:
    return Graph.model_validate(
        {
            "dsl_version": 1,
            "kind": kind,
            "nodes": nodes,
            "edges": edges or [],
            "conversation_variables": conversation_variables or [],
        }
    )


def names(graph: Graph, node_id: str) -> list[str]:
    return [item.dotted for item in available_variables(graph, graph.kind, node_id)]


def find(graph: Graph, node_id: str, dotted: str) -> ScopeVariable:
    found = [
        item for item in available_variables(graph, graph.kind, node_id) if item.dotted == dotted
    ]
    assert len(found) == 1, dotted
    return found[0]


START = {"id": "start", "type": "start"}


# ---------------------------------------------------------------- 顺序与分组


def test_sys_comes_first_and_only_sys_is_trusted() -> None:
    graph = make("chat", [START, tpl("tpl_1")], [link("start", "tpl_1")])
    variables = available_variables(graph, AgentKind.CHAT, "tpl_1")
    assert [item.dotted for item in variables] == [*SYS_NAMES, *CHAT_START]
    assert [item.trusted for item in variables] == [True] * len(SYS_NAMES) + [False, False]
    assert {item.source for item in variables[: len(SYS_NAMES)]} == {"sys"}
    assert find(graph, "tpl_1", "sys.department_names").type == VarType.ARRAY_STRING


def test_nodes_are_ordered_by_id_code_point_not_by_distance() -> None:
    """按 id 的码点序：llm_10 在 llm_2 之前，离得近的 zeta 也排在 alpha 之后。"""
    nodes = [START, tpl("zeta"), tpl("alpha"), tpl("llm_2"), tpl("llm_10"), tpl("last")]
    edges = [
        link("start", "llm_2"),
        link("llm_2", "llm_10"),
        link("llm_10", "alpha"),
        link("alpha", "zeta"),
        link("zeta", "last"),
    ]
    graph = make("task", nodes, edges)
    assert names(graph, "last") == [
        *SYS_NAMES,
        "alpha.output",
        "llm_10.output",
        "llm_2.output",
        "zeta.output",
    ]


def test_conversation_variables_only_for_chat() -> None:
    conv = [
        {"name": "topic", "type": "string"},
        {"name": "", "type": "number"},
        {"name": "topic", "type": "number"},
        {"name": "ids", "type": "array[string]"},
    ]
    chat = make("chat", [START, tpl("tpl_1")], [link("start", "tpl_1")], conv)
    assert names(chat, "tpl_1") == [*SYS_NAMES, "conv.topic", "conv.ids", *CHAT_START]
    assert find(chat, "tpl_1", "conv.topic").type == VarType.STRING
    assert find(chat, "tpl_1", "conv.topic").source == "conv"
    task = make("task", [START, tpl("tpl_1")], [link("start", "tpl_1")], conv)
    assert names(task, "tpl_1") == SYS_NAMES


def test_start_outputs_depend_on_kind() -> None:
    start = {
        "id": "start",
        "type": "start",
        "config": {"inputs": [{"name": "dept", "type": "string"}, {"name": "", "type": "number"}]},
    }
    chat = make("chat", [start, tpl("tpl_1")], [link("start", "tpl_1")])
    assert names(chat, "tpl_1") == [*SYS_NAMES, *CHAT_START, "start.dept"]
    assert find(chat, "tpl_1", "start.files").type == VarType.ARRAY_FILE
    task = make("task", [start, tpl("tpl_1")], [link("start", "tpl_1")])
    assert names(task, "tpl_1") == [*SYS_NAMES, "start.dept"]


def test_declared_input_with_a_fixed_name_keeps_the_fixed_one() -> None:
    start = {
        "id": "start",
        "type": "start",
        "config": {"inputs": [{"name": "query", "type": "number"}]},
    }
    graph = make("chat", [start, tpl("tpl_1")], [link("start", "tpl_1")])
    assert names(graph, "tpl_1") == [*SYS_NAMES, *CHAT_START]
    assert find(graph, "tpl_1", "start.query").type == VarType.STRING


def test_start_is_everywhere_except_the_start_node_itself() -> None:
    graph = make("chat", [START, tpl("lonely")])
    assert names(graph, "start") == SYS_NAMES
    assert names(graph, "lonely") == [*SYS_NAMES, *CHAT_START]


def test_no_start_node_means_no_start_group() -> None:
    graph = make("chat", [tpl("tpl_1"), tpl("tpl_2")], [link("tpl_1", "tpl_2")])
    assert names(graph, "tpl_2") == [*SYS_NAMES, "tpl_1.output"]


def test_a_non_start_node_called_start_gives_no_start_group() -> None:
    graph = make("task", [tpl("start"), tpl("tpl_1")], [link("start", "tpl_1")])
    assert names(graph, "tpl_1") == SYS_NAMES


# ---------------------------------------------------------------- 上游


def test_upstream_follows_every_outlet() -> None:
    branch = {
        "id": "if_1",
        "type": "if_else",
        "config": {
            "cases": [
                {
                    "id": "yes",
                    "condition": {"items": [{"left": {"ref": ["start", "query"]}, "op": "empty"}]},
                }
            ]
        },
    }
    nodes = [START, branch, tpl("tpl_a"), tpl("tpl_b"), {"id": "answer", "type": "answer"}]
    edges = [
        link("start", "if_1"),
        link("if_1", "tpl_a", "yes"),
        link("if_1", "tpl_b", "else"),
        link("tpl_a", "answer"),
        link("tpl_b", "answer"),
    ]
    graph = make("chat", nodes, edges)
    assert names(graph, "answer") == [*SYS_NAMES, *CHAT_START, "tpl_a.output", "tpl_b.output"]
    assert names(graph, "tpl_b") == [*SYS_NAMES, *CHAT_START]


def test_a_node_is_not_its_own_upstream_in_a_cycle() -> None:
    edges = [link("start", "tpl_1"), link("tpl_1", "tpl_2"), link("tpl_2", "tpl_1")]
    graph = make("task", [START, tpl("tpl_1"), tpl("tpl_2")], edges)
    assert names(graph, "tpl_1") == [*SYS_NAMES, "tpl_2.output"]
    assert names(graph, "tpl_2") == [*SYS_NAMES, "tpl_1.output"]


def test_edges_with_a_missing_end_are_ignored() -> None:
    edges = [link("ghost", "tpl_1"), link("tpl_1", "nowhere"), link("start", "tpl_1")]
    graph = make("task", [START, tpl("tpl_1")], edges)
    assert names(graph, "tpl_1") == SYS_NAMES


def test_nodes_named_like_a_namespace_stay_out() -> None:
    nodes = [START, tpl("conv"), tpl("sys"), tpl("tpl_1")]
    edges = [link("start", "conv"), link("conv", "sys"), link("sys", "tpl_1")]
    conv = [{"name": "topic", "type": "string"}]
    graph = make("chat", nodes, edges, conv)
    assert names(graph, "tpl_1") == [*SYS_NAMES, "conv.topic", *CHAT_START]
    assert "conv.output" not in [item.dotted for item in graph_variables(graph, AgentKind.CHAT)]


def test_end_outputs_take_the_type_of_what_they_reference() -> None:
    """结束节点没有出口；连线校验会报这条线，作用域照样按它算。"""
    end = {
        "id": "end",
        "type": "end",
        "config": {
            "outputs": [
                {"name": "text", "value": {"ref": ["tpl_1", "output"]}},
                {"name": "lost", "value": {"ref": ["ghost", "x"]}},
                {"name": "empty"},
                {"name": "", "value": {"ref": ["tpl_1", "output"]}},
            ]
        },
    }
    nodes = [START, tpl("tpl_1"), end, tpl("after")]
    edges = [link("start", "tpl_1"), link("tpl_1", "end"), link("end", "after")]
    graph = make("task", nodes, edges)
    assert names(graph, "after") == [
        *SYS_NAMES,
        "end.text",
        "end.lost",
        "end.empty",
        "tpl_1.output",
    ]
    assert find(graph, "after", "end.text").type == VarType.STRING
    assert find(graph, "after", "end.lost").type is None
    assert find(graph, "after", "end.empty").type is None


# ---------------------------------------------------------------- 失败分支


def fail_branch_graph(on_error: str = "fail_branch") -> Graph:
    llm = {
        "id": "llm",
        "type": "llm",
        "config": {"prompt": "x"},
        "error_policy": {"on_error": on_error},
    }
    nodes = [START, llm, tpl("tpl_err"), tpl("tpl_ok"), tpl("both")]
    edges = [
        link("start", "llm"),
        link("llm", "tpl_ok"),
        link("llm", "tpl_err", "error"),
        link("tpl_ok", "both"),
        link("tpl_err", "both"),
    ]
    return make("task", nodes, edges)


def test_failure_outputs_only_on_the_error_side() -> None:
    graph = fail_branch_graph()
    failure = ["llm.text", "llm.error_code", "llm.error_message"]
    assert names(graph, "tpl_err") == [*SYS_NAMES, *failure]
    assert names(graph, "tpl_ok") == [*SYS_NAMES, "llm.text"]
    # 第 13.2 节：能从 error 出口走到就能引用，经别的出口也能走到不影响
    assert names(graph, "both") == [*SYS_NAMES, *failure, "tpl_err.output", "tpl_ok.output"]
    assert find(graph, "tpl_err", "llm.error_code").type == VarType.STRING


def test_failure_outputs_need_the_fail_branch_policy() -> None:
    graph = fail_branch_graph(on_error="terminate")
    assert names(graph, "tpl_err") == [*SYS_NAMES, "llm.text"]


# ---------------------------------------------------------------- 整张图与工具函数


def test_graph_variables_lists_every_declaration() -> None:
    """不管引用的位置，按 id 排；选了失败分支的节点带上两个失败输出。"""
    graph = fail_branch_graph()
    dotted = [item.dotted for item in graph_variables(graph, AgentKind.TASK)]
    assert dotted == [
        *SYS_NAMES,
        "both.output",
        "llm.text",
        "llm.error_code",
        "llm.error_message",
        "tpl_err.output",
        "tpl_ok.output",
    ]


def test_unknown_node_raises_key_error() -> None:
    graph = make("chat", [START])
    with pytest.raises(KeyError):
        available_variables(graph, AgentKind.CHAT, "ghost")


def test_scope_variable_key_and_dotted() -> None:
    variable = ScopeVariable("llm", "text", VarType.STRING, trusted=False, source="node")
    assert variable.key == ("llm", "text")
    assert variable.dotted == "llm.text"


def test_graph_links_dedupe_and_skip_dangling_edges() -> None:
    edges = [
        link("start", "tpl_1"),
        link("start", "tpl_1", "else"),
        link("start", "ghost"),
        link("tpl_1", "tpl_2"),
    ]
    graph = make("task", [START, tpl("tpl_1"), tpl("tpl_2")], edges)
    links = graph_links(graph)
    assert dict(links.successors) == {"start": ("tpl_1",), "tpl_1": ("tpl_2",), "tpl_2": ()}
    assert dict(links.predecessors) == {"start": (), "tpl_1": ("start",), "tpl_2": ("tpl_1",)}
    assert reachable(["tpl_1"], links.successors) == {"tpl_1", "tpl_2"}
    assert reachable([], links.successors) == set()


def test_duplicate_ids_keep_the_first_and_do_not_crash() -> None:
    """保存草稿时 id 重复就被拒绝；万一传进来，留第一个。"""
    first = {
        "id": "start",
        "type": "start",
        "config": {"inputs": [{"name": "a", "type": "string"}]},
    }
    second = {
        "id": "start",
        "type": "start",
        "config": {"inputs": [{"name": "b", "type": "string"}]},
    }
    graph = make("task", [first, second, tpl("tpl_1")], [link("start", "tpl_1")])
    assert list(nodes_by_id(graph)) == ["start", "tpl_1"]
    assert names(graph, "tpl_1") == [*SYS_NAMES, "start.a"]
