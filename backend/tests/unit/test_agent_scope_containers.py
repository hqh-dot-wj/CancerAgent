"""推导类型与容器的作用域（docs/design/agent-v1.md 第 28.1 节）。

类型跟着引用走的输出（结束、迭代、聚合）和容器变量按规格的钩子推导，推不出来、绕成环的为 None；
容器内的节点能用同一容器里的上游、容器在主图里的上游和容器变量，容器外看不到容器内；
body_variables 是容器每轮跑完时取值的引用能用的。整图的样例在 test_agent_dsl_fixtures.py。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import Graph, VarType
from app.agent.dsl.node_base import OutputDecl
from app.agent.dsl.scope import (
    available_variables,
    body_variables,
    container_parents,
    graph_variables,
    nodes_by_id,
    resolved_outputs,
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
TAGS_START = {
    "id": "start",
    "type": "start",
    "config": {"inputs": [{"name": "tags", "type": "array[string]"}, {"name": "q"}]},
}
START_NAMES = ["start.tags", "start.q"]


def link(source: str, target: str, handle: str = "out") -> dict[str, str]:
    return {"source": source, "source_handle": handle, "target": target}


def ref(namespace: str, name: str) -> dict[str, Any]:
    return {"ref": [namespace, name]}


def tpl(node_id: str, text: str = "x", **extra: Any) -> dict[str, Any]:
    return {"id": node_id, "type": "template", "config": {"template": text}, **extra}


def llm(node_id: str, **extra: Any) -> dict[str, Any]:
    return {"id": node_id, "type": "llm", "config": {"prompt": "x"}, **extra}


def make(nodes: list[dict[str, Any]], edges: list[dict[str, str]], kind: str = "task") -> Graph:
    return Graph.model_validate({"dsl_version": 1, "kind": kind, "nodes": nodes, "edges": edges})


def names(graph: Graph, node_id: str) -> list[str]:
    return [item.dotted for item in available_variables(graph, graph.kind, node_id)]


def body_names(graph: Graph, node_id: str) -> list[str]:
    return [item.dotted for item in body_variables(graph, graph.kind, node_id)]


def typed(graph: Graph, node_id: str) -> dict[str, tuple[VarType | None, str]]:
    return {
        item.dotted: (item.type, item.source)
        for item in available_variables(graph, graph.kind, node_id)
    }


def iteration_graph() -> Graph:
    """start → it_1 → after → end；it_1 里 inner_a → inner_b，收集 inner_b.text。"""
    it_1 = {
        "id": "it_1",
        "type": "iteration",
        "config": {"items": ref("start", "tags"), "output": ref("inner_b", "text")},
    }
    end = {
        "id": "end",
        "type": "end",
        "config": {"outputs": [{"name": "list", "value": ref("it_1", "output")}]},
    }
    nodes = [
        TAGS_START,
        it_1,
        tpl("inner_a", "{{#it_1.item#}}", parent_id="it_1"),
        llm("inner_b", parent_id="it_1"),
        tpl("after"),
        end,
    ]
    edges = [
        link("start", "it_1"),
        link("it_1", "inner_a", "body"),
        link("inner_a", "inner_b"),
        link("it_1", "after"),
        link("after", "end"),
    ]
    return make(nodes, edges)


# ---------------------------------------------------------------- 推导类型


def test_derived_outputs_follow_what_they_reference() -> None:
    graph = iteration_graph()
    assert typed(graph, "after")["it_1.output"] == (VarType.ARRAY_STRING, "node")
    assert resolved_outputs(graph, AgentKind.TASK, "end") == (
        OutputDecl("list", VarType.ARRAY_STRING),
    )
    assert resolved_outputs(graph, AgentKind.TASK, "it_1") == (
        OutputDecl("output", VarType.ARRAY_STRING),
    )


def aggregator(node_id: str, *groups: dict[str, Any]) -> dict[str, Any]:
    return {"id": node_id, "type": "aggregator", "config": {"groups": list(groups)}}


def test_aggregator_types() -> None:
    """first 同第一个引用，all 是它的数组；第一个引用是数组时 all 推不出来。"""
    agg = aggregator(
        "agg",
        {"name": "first", "refs": [ref("start", "q"), ref("start", "tags")]},
        {"name": "all", "mode": "all", "refs": [ref("start", "q"), ref("start", "q")]},
        {"name": "lists", "mode": "all", "refs": [ref("start", "tags"), ref("start", "q")]},
        {"name": "lost", "refs": [ref("ghost", "x"), ref("start", "q")]},
    )
    graph = make([TAGS_START, agg], [link("start", "agg")])
    assert resolved_outputs(graph, AgentKind.TASK, "agg") == (
        OutputDecl("first", VarType.STRING),
        OutputDecl("all", VarType.ARRAY_STRING),
        OutputDecl("lists", None),
        OutputDecl("lost", None),
    )


def test_reference_cycles_give_none() -> None:
    """引用之间绕成环（图本身不合法）推不出来；同一个节点里不在环上的照样推得出。"""
    first = aggregator(
        "agg_a",
        {"name": "v", "refs": [ref("agg_b", "v"), ref("start", "q")]},
        {"name": "w", "refs": [ref("start", "q"), ref("start", "q")]},
    )
    second = aggregator("agg_b", {"name": "v", "refs": [ref("agg_a", "v"), ref("start", "q")]})
    graph = make([TAGS_START, first, second], [link("start", "agg_a"), link("agg_a", "agg_b")])
    for node_id in ("agg_a", "agg_b"):
        types = {item.name: item.type for item in resolved_outputs(graph, AgentKind.TASK, node_id)}
        assert types["v"] is None
    assert typed(graph, "agg_b")["agg_a.w"] == (VarType.STRING, "node")


def test_iteration_collecting_an_array_is_unknown() -> None:
    graph = iteration_graph()
    data = graph.model_dump()
    data["nodes"][1]["config"]["output"] = ref("start", "tags")
    assert typed(Graph.model_validate(data), "after")["it_1.output"] == (None, "node")


def test_failure_outputs_have_types_for_derivation() -> None:
    """失败分支的 error_message 是 string，聚合、结束节点引用它推得出类型；没选失败分支就没有。"""
    for on_error, expected in (("fail_branch", VarType.STRING), ("terminate", None)):
        agg = aggregator("agg", {"name": "why", "refs": [ref("llm", "error_message")]})
        nodes = [TAGS_START, llm("llm", error_policy={"on_error": on_error}), agg]
        graph = make(nodes, [link("start", "llm"), link("llm", "agg", "error")])
        assert resolved_outputs(graph, AgentKind.TASK, "agg") == (OutputDecl("why", expected),)


def test_resolved_outputs_leave_out_failure_outputs() -> None:
    graph = make([TAGS_START, llm("llm", error_policy={"on_error": "fail_branch"})], [])
    assert resolved_outputs(graph, AgentKind.TASK, "llm") == (OutputDecl("text", VarType.STRING),)
    with pytest.raises(KeyError):
        resolved_outputs(graph, AgentKind.TASK, "ghost")


# ---------------------------------------------------------------- 容器内


def test_inner_nodes_see_container_variables_and_their_upstream() -> None:
    graph = iteration_graph()
    assert names(graph, "inner_a") == [*SYS_NAMES, *START_NAMES, "it_1.item", "it_1.index"]
    # 节点组和容器变量组一起按 id 排
    assert names(graph, "inner_b") == [
        *SYS_NAMES,
        *START_NAMES,
        "inner_a.output",
        "it_1.item",
        "it_1.index",
    ]
    variables = typed(graph, "inner_b")
    assert variables["it_1.item"] == (VarType.STRING, "container")
    assert variables["it_1.index"] == (VarType.NUMBER, "container")
    assert all(not item.trusted for item in available_variables(graph, graph.kind, "inner_b")[8:])


def test_inner_nodes_see_what_the_container_sees() -> None:
    """容器在主图里的上游也能用，失败分支的两个变量按容器在不在 error 一侧算。"""
    it_1 = {"id": "it_1", "type": "iteration", "config": {"items": ref("start", "tags")}}
    nodes = [
        TAGS_START,
        llm("llm", error_policy={"on_error": "fail_branch"}),
        tpl("pre"),
        it_1,
        tpl("inner", parent_id="it_1"),
    ]
    edges = [
        link("start", "llm"),
        link("llm", "pre"),
        link("llm", "it_1", "error"),
        link("pre", "it_1"),
        link("it_1", "inner", "body"),
    ]
    graph = make(nodes, edges)
    failure = ["llm.text", "llm.error_code", "llm.error_message"]
    container = ["it_1.item", "it_1.index"]
    assert names(graph, "inner") == [*SYS_NAMES, *START_NAMES, *container, *failure, "pre.output"]
    # 容器自己的输出不在内
    assert "it_1.output" not in names(graph, "inner")


def test_failure_outputs_of_inner_nodes() -> None:
    """容器内只在 error 一侧能用；body_variables 里选了失败分支的都带上。"""
    loop = {"id": "loop_1", "type": "loop"}
    nodes = [
        TAGS_START,
        loop,
        llm("ask", parent_id="loop_1", error_policy={"on_error": "fail_branch"}),
        tpl("ok", parent_id="loop_1"),
        tpl("oops", parent_id="loop_1"),
    ]
    edges = [
        link("start", "loop_1"),
        link("loop_1", "ask", "body"),
        link("ask", "ok"),
        link("ask", "oops", "error"),
    ]
    graph = make(nodes, edges)
    assert names(graph, "ok") == [*SYS_NAMES, *START_NAMES, "ask.text", "loop_1.index"]
    assert names(graph, "oops") == [
        *SYS_NAMES,
        *START_NAMES,
        "ask.text",
        "ask.error_code",
        "ask.error_message",
        "loop_1.index",
    ]
    assert body_names(graph, "loop_1") == [
        *SYS_NAMES,
        *START_NAMES,
        "ask.text",
        "ask.error_code",
        "ask.error_message",
        "loop_1.index",
        "ok.output",
        "oops.output",
    ]


def test_body_variables_cover_every_inner_node() -> None:
    graph = iteration_graph()
    assert body_names(graph, "it_1") == [
        *SYS_NAMES,
        *START_NAMES,
        "inner_a.output",
        "inner_b.text",
        "it_1.item",
        "it_1.index",
    ]
    with pytest.raises(KeyError):
        body_variables(graph, AgentKind.TASK, "ghost")


def test_loop_container_variables_and_outputs() -> None:
    """循环变量既是容器变量，也是循环的输出；容器变量先列 index。"""
    loop = {
        "id": "loop_1",
        "type": "loop",
        "config": {
            "variables": [
                {"name": "draft", "type": "string"},
                {"name": "", "type": "number"},
                {"name": "score", "type": "number"},
            ]
        },
    }
    nodes = [TAGS_START, loop, tpl("inner", parent_id="loop_1"), tpl("after")]
    edges = [link("start", "loop_1"), link("loop_1", "inner", "body"), link("loop_1", "after")]
    graph = make(nodes, edges)
    container = ["loop_1.index", "loop_1.draft", "loop_1.score"]
    assert names(graph, "inner") == [*SYS_NAMES, *START_NAMES, *container]
    assert names(graph, "after") == [
        *SYS_NAMES,
        *START_NAMES,
        "loop_1.draft",
        "loop_1.score",
        "loop_1.iterations",
    ]
    assert typed(graph, "after")["loop_1.draft"] == (VarType.STRING, "node")


# ---------------------------------------------------------------- 容器外与整张图


def test_outside_never_sees_inside() -> None:
    """跨边界的连线（校验报 CONTAINER_EDGE_CROSSING）不让容器内的节点成为外面的上游。"""
    graph = iteration_graph()
    data = graph.model_dump()
    data["edges"].extend([link("inner_b", "after"), link("start", "inner_b")])
    crossed = Graph.model_validate(data)
    assert names(crossed, "after") == [*SYS_NAMES, *START_NAMES, "it_1.output"]
    assert names(crossed, "inner_b") == names(graph, "inner_b")


def test_graph_variables_list_inner_outputs_and_container_variables() -> None:
    """所以从容器外引用它们报 REF_NOT_UPSTREAM，不是 REF_NOT_FOUND；同一个 id 的输出在前。"""
    variables = graph_variables(iteration_graph(), AgentKind.TASK)
    assert [item.dotted for item in variables] == [
        *SYS_NAMES,
        *START_NAMES,
        "after.output",
        "end.list",
        "inner_a.output",
        "inner_b.text",
        "it_1.output",
        "it_1.item",
        "it_1.index",
    ]
    sources = {item.dotted: item.source for item in variables}
    assert (sources["it_1.output"], sources["it_1.item"]) == ("node", "container")


def test_invalid_parents_count_as_the_main_graph() -> None:
    """parent_id 指向不存在的、不是容器的节点或自己：按主图上的节点算（校验报 FIELD_INVALID）。"""
    nodes = [
        TAGS_START,
        {"id": "loop_1", "type": "loop", "parent_id": "loop_1"},
        tpl("a", parent_id="ghost"),
        tpl("b", parent_id="a"),
    ]
    graph = make(nodes, [link("start", "loop_1"), link("loop_1", "a"), link("a", "b")])
    assert container_parents(nodes_by_id(graph)) == {
        "start": None,
        "loop_1": None,
        "a": None,
        "b": None,
    }
    assert names(graph, "b") == [*SYS_NAMES, *START_NAMES, "a.output", "loop_1.iterations"]


def test_nested_containers_stack_their_variables() -> None:
    """容器不能嵌套（校验报 CONTAINER_NODE_FORBIDDEN），作用域照样一层层算。

    parent_id 绕成环也不卡住。
    """
    nodes = [
        TAGS_START,
        {"id": "loop_1", "type": "loop"},
        {"id": "it_in", "type": "iteration", "parent_id": "loop_1"},
        tpl("deep", parent_id="it_in"),
        {"id": "loop_a", "type": "loop", "parent_id": "loop_b"},
        {"id": "loop_b", "type": "loop", "parent_id": "loop_a"},
        tpl("stuck", parent_id="loop_a"),
    ]
    edges = [
        link("start", "loop_1"),
        link("loop_1", "it_in", "body"),
        link("it_in", "deep", "body"),
    ]
    graph = make(nodes, edges)
    assert names(graph, "deep") == [
        *SYS_NAMES,
        *START_NAMES,
        "it_in.item",
        "it_in.index",
        "loop_1.index",
    ]
    assert names(graph, "stuck") == [*SYS_NAMES, *START_NAMES, "loop_a.index", "loop_b.index"]
