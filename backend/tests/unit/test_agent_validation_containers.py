"""容器的校验（docs/design/agent-v1.md 第 28.1、28.2 节）。

结构：parent_id 指向迭代或循环；容器里不放开始、结束、回复、人工输入和另一个容器；连线不跨
容器的边界（容器的 body 连向自己里面的节点除外）；容器内从 body 走得到，不要求走到终点，
没有出线的节点是一轮的终点。引用：body_ref_sites 按每轮跑完时的作用域查，容器外看不到容器内，
迭代的 items 要是数组、收集的不能是数组，循环变量的初值和更新同类型。
每个问题码的最小用例在 test_agent_validation_structure.py，整图的样例在 test_agent_dsl_fixtures.py。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import Graph, limit_bounds
from app.agent.enums import AgentKind
from app.agent.validation import Issue, IssueEdge, validate_draft
from app.agent.validation.structure import check_structure

pytestmark = pytest.mark.unit

BOUNDS = limit_bounds(max_node_executions=100, timeout_seconds=300, max_run_tokens=200_000)
MODEL = {"model_or_route": "@default/chat"}
START: dict[str, Any] = {"id": "start", "type": "start"}
ANSWER: dict[str, Any] = {"id": "answer", "type": "answer", "config": {"text": "好的"}}
LOOP: dict[str, Any] = {"id": "loop_1", "type": "loop"}

Found = tuple[str, str | None, str | None]


def link(source: str, target: str, handle: str = "out") -> dict[str, str]:
    return {"source": source, "source_handle": handle, "target": target}


def ref(namespace: str, name: str) -> dict[str, Any]:
    return {"ref": [namespace, name]}


def edge(source: str, handle: str, target: str) -> IssueEdge:
    return IssueEdge(source=source, source_handle=handle, target=target)


def tpl(node_id: str, text: str = "x", **extra: Any) -> dict[str, Any]:
    return {"id": node_id, "type": "template", "config": {"template": text}, **extra}


def make(kind: str, nodes: list[dict[str, Any]], edges: list[dict[str, str]]) -> Graph:
    return Graph.model_validate({"dsl_version": 1, "kind": kind, "nodes": nodes, "edges": edges})


def check(graph: Graph) -> list[Issue]:
    return check_structure(graph, graph.kind, BOUNDS)


def found(graph: Graph) -> list[Found]:
    return [(item.code.value, item.node_id, item.path) for item in check(graph)]


class NoResources:
    """资源校验当作没有问题：这里只看结构和引用。"""

    async def check(self, graph: Graph, *, kind: AgentKind, with_permissions: bool) -> list[Issue]:
        return []


async def validated(graph: Graph) -> list[Issue]:
    return await validate_draft(graph, kind=graph.kind, bounds=BOUNDS, resources=NoResources())


async def ref_issues(graph: Graph) -> list[tuple[str, str | None, str | None, dict[str, Any]]]:
    return [
        (item.code.value, item.node_id, item.path, dict(item.params))
        for item in await validated(graph)
    ]


def loop_with(*inner: dict[str, Any], body: str | None = None) -> Graph:
    """start → loop_1 → answer，inner 放进 loop_1，body 连向 body 指定的节点。"""
    nodes = [START, LOOP, *({**node, "parent_id": "loop_1"} for node in inner), ANSWER]
    edges = [link("start", "loop_1"), link("loop_1", "answer")]
    if body is not None:
        edges.append(link("loop_1", body, "body"))
    return make("chat", nodes, edges)


# ---------------------------------------------------------------- 第 3 步：parent_id 与能放的节点


def test_parent_id_must_point_at_a_container() -> None:
    """不存在、不是容器、指向自己都报 FIELD_INVALID；这些节点按主图上的节点算，不再报跨边界。"""
    nodes = [
        START,
        {**LOOP, "parent_id": "loop_1"},
        tpl("x", parent_id="ghost"),
        tpl("y", parent_id="x"),
        {**ANSWER, "id": "reply", "parent_id": "y"},
        ANSWER,
    ]
    edges = [
        link("start", "loop_1"),
        link("loop_1", "x"),
        link("x", "y"),
        link("y", "reply"),
        link("y", "answer"),
    ]
    assert found(make("chat", nodes, edges)) == [
        ("FIELD_INVALID", "loop_1", "/parent_id"),
        ("FIELD_INVALID", "x", "/parent_id"),
        ("FIELD_INVALID", "y", "/parent_id"),
        ("FIELD_INVALID", "reply", "/parent_id"),
    ]


def test_forbidden_nodes_name_their_type() -> None:
    form = {"id": "form", "type": "human_input"}
    graph = loop_with(
        tpl("ok"),
        {**ANSWER, "id": "reply"},
        form,
        {"id": "it_in", "type": "iteration"},
        {"id": "loop_in", "type": "loop"},
        body="ok",
    )
    issues = check(graph)
    assert [(item.code.value, item.node_id, item.path, item.params) for item in issues] == [
        ("CONTAINER_NODE_FORBIDDEN", "reply", "/parent_id", {"node_type": "answer"}),
        ("CONTAINER_NODE_FORBIDDEN", "form", "/parent_id", {"node_type": "human_input"}),
        ("CONTAINER_NODE_FORBIDDEN", "it_in", "/parent_id", {"node_type": "iteration"}),
        ("CONTAINER_NODE_FORBIDDEN", "loop_in", "/parent_id", {"node_type": "loop"}),
    ]


def test_start_and_end_cannot_be_inside() -> None:
    nodes = [
        {**START, "parent_id": "loop_1"},
        LOOP,
        {"id": "end", "type": "end", "parent_id": "loop_1"},
    ]
    assert found(make("task", nodes, [])) == [
        ("CONTAINER_NODE_FORBIDDEN", "start", "/parent_id"),
        ("CONTAINER_NODE_FORBIDDEN", "end", "/parent_id"),
    ]


# ---------------------------------------------------------------- 第 3 步：跨边界的连线


def test_edges_must_stay_inside_their_scope() -> None:
    """两端所在的作用域不同就报，落在连线上；body 只能连向自己里面的节点。"""
    iteration = {
        "id": "it_1",
        "type": "iteration",
        "config": {"items": ref("sys", "department_names"), "output": ref("b", "output")},
    }
    nodes = [START, LOOP, iteration, tpl("a", parent_id="loop_1"), tpl("b", parent_id="it_1")]
    edges = [
        link("start", "loop_1"),
        link("loop_1", "a", "body"),
        link("loop_1", "b", "body"),
        link("it_1", "b", "body"),
        link("a", "b"),
        link("loop_1", "it_1"),
        link("it_1", "answer"),
        link("loop_1", "it_1", "body"),
    ]
    issues = check(make("chat", [*nodes, ANSWER], edges))
    assert [(item.code.value, item.node_id, item.edge) for item in issues] == [
        ("CONTAINER_EDGE_CROSSING", "loop_1", edge("loop_1", "body", "b")),
        ("CONTAINER_EDGE_CROSSING", "loop_1", edge("loop_1", "body", "it_1")),
        ("CONTAINER_EDGE_CROSSING", "a", edge("a", "out", "b")),
    ]


def test_out_of_a_container_cannot_enter_it() -> None:
    graph = loop_with(tpl("a"), body="a")
    edges = [*graph.model_dump()["edges"], link("loop_1", "a"), link("a", "answer")]
    issues = check(make("chat", graph.model_dump()["nodes"], edges))
    assert [(item.code.value, item.node_id, item.edge) for item in issues] == [
        ("CONTAINER_EDGE_CROSSING", "loop_1", edge("loop_1", "out", "a")),
        ("CONTAINER_EDGE_CROSSING", "a", edge("a", "out", "answer")),
    ]


# ---------------------------------------------------------------- 第 4–6 步


def test_cycles_inside_a_container() -> None:
    graph = loop_with(tpl("a"), tpl("b"), body="a")
    edges = [*graph.model_dump()["edges"], link("a", "b"), link("b", "a")]
    assert found(make("chat", graph.model_dump()["nodes"], edges)) == [
        ("CYCLE", "a", None),
        ("CYCLE", "b", None),
    ]


def test_inner_nodes_are_reached_from_the_body() -> None:
    """容器内从 body 走；一轮在没有出线的节点结束，不报 PATH_NOT_TERMINATED，也不报出口没连线。"""
    graph = loop_with(tpl("a"), tpl("b"), tpl("lost"), body="a")
    edges = [*graph.model_dump()["edges"], link("a", "b")]
    nodes = graph.model_dump()["nodes"]
    assert found(make("chat", nodes, edges)) == [("NODE_UNREACHABLE", "lost", None)]
    reachable = [node for node in nodes if node["id"] != "lost"]
    assert found(make("chat", reachable, edges)) == []


def test_the_inside_of_an_unreachable_container() -> None:
    """容器自己按普通节点算；里面的节点只看从 body 走不走得到。"""
    nodes = [START, tpl("t"), LOOP, tpl("a", parent_id="loop_1"), ANSWER]
    edges = [
        link("start", "t"),
        link("t", "answer"),
        link("loop_1", "a", "body"),
        link("loop_1", "answer"),
    ]
    assert found(make("chat", nodes, edges)) == [("NODE_UNREACHABLE", "loop_1", None)]


def test_containers_must_reach_the_terminal() -> None:
    nodes = [START, tpl("t"), LOOP, tpl("a", parent_id="loop_1"), ANSWER]
    edges = [
        link("start", "t"),
        link("t", "answer"),
        link("start", "loop_1"),
        link("loop_1", "a", "body"),
    ]
    assert found(make("chat", nodes, edges)) == [("PATH_NOT_TERMINATED", "loop_1", None)]


def test_outlets_inside_containers() -> None:
    """有出线的内部节点照常查出口；body 没连线和别的出口一样给 warning。"""
    condition = {"items": [{"left": ref("loop_1", "index"), "op": "not_empty"}]}
    cases = [{"id": case_id, "condition": condition} for case_id in ("yes", "no")]
    branch = {"id": "if_in", "type": "if_else", "config": {"cases": cases}}
    graph = loop_with(branch, tpl("a"), body="if_in")
    edges = [*graph.model_dump()["edges"], link("if_in", "a", "yes")]
    issues = check(make("chat", graph.model_dump()["nodes"], edges))
    assert [(item.code.value, item.node_id, item.params) for item in issues] == [
        ("OUTLET_UNCONNECTED", "if_in", {"handle": "no"})
    ]
    issues = check(loop_with())
    assert [(item.code.value, item.level.value, item.params) for item in issues] == [
        ("OUTLET_UNCONNECTED", "warning", {"handle": "body"})
    ]


# ---------------------------------------------------------------- 引用


def iteration_graph(items: dict[str, Any], output: dict[str, Any], *inner: dict[str, Any]) -> Graph:
    """任务型：start → it_1 → end，inner 放进 it_1，body 连向第一个、其余依次相连。"""
    start = {
        "id": "start",
        "type": "start",
        "config": {"inputs": [{"name": "q"}, {"name": "tags", "type": "array[string]"}]},
    }
    it_1 = {"id": "it_1", "type": "iteration", "config": {"items": items, "output": output}}
    end = {
        "id": "end",
        "type": "end",
        "config": {"outputs": [{"name": "list", "value": ref("it_1", "output")}]},
    }
    inside = [{**node, "parent_id": "it_1"} for node in inner]
    edges = [link("start", "it_1"), link("it_1", "end"), link("it_1", inside[0]["id"], "body")]
    edges.extend(link(a["id"], b["id"]) for a, b in zip(inside, inside[1:], strict=False))
    return make("task", [start, it_1, *inside, end], edges)


async def test_a_valid_iteration() -> None:
    graph = iteration_graph(
        ref("start", "tags"),
        ref("b", "output"),
        tpl("a", "{{#it_1.item#}}{{#it_1.index#}}{{#start.q#}}"),
        tpl("b", "{{#a.output#}}{{#it_1.item#}}"),
    )
    assert await validated(graph) == []


async def test_iteration_items_and_output_types() -> None:
    """items 不是数组、收集的是数组都报 REF_TYPE_MISMATCH；output 可以引用容器内的任何节点。"""
    pick = {
        "id": "pick",
        "type": "parameter_extractor",
        "config": {"model": MODEL, "query": "{{#it_1.item#}}", "parameters": [{"name": "kw"}]},
    }
    graph = iteration_graph(ref("start", "q"), ref("pick", "missing"), tpl("a"), pick)
    assert await ref_issues(graph) == [
        ("REF_TYPE_MISMATCH", "it_1", "/config/items", {"ref": "start.q"}),
        ("REF_TYPE_MISMATCH", "it_1", "/config/output", {"ref": "pick.missing"}),
    ]


async def test_scope_boundaries() -> None:
    """容器外看不到容器内，容器内看不到容器自己的输出。

    都报 REF_NOT_UPSTREAM，不是 REF_NOT_FOUND。
    """
    graph = iteration_graph(
        ref("start", "tags"),
        ref("a", "output"),
        tpl("a", "{{#it_1.output#}}{{#ghost.x#}}"),
    )
    data = graph.model_dump()
    data["nodes"][-1]["config"]["outputs"].extend(
        [
            {"name": "inner", "value": ref("a", "output")},
            {"name": "item", "value": ref("it_1", "item")},
        ]
    )
    assert await ref_issues(Graph.model_validate(data)) == [
        ("REF_NOT_UPSTREAM", "a", "/config/template", {"ref": "it_1.output"}),
        ("REF_NOT_FOUND", "a", "/config/template", {"ref": "ghost.x"}),
        ("REF_NOT_UPSTREAM", "end", "/config/outputs/1/value", {"ref": "a.output"}),
        ("REF_NOT_UPSTREAM", "end", "/config/outputs/2/value", {"ref": "it_1.item"}),
    ]


async def test_failure_outputs_inside_the_body_scope() -> None:
    """容器内选了失败分支的节点，每轮跑完时能取它的 error_message。"""
    llm = {
        "id": "llm",
        "type": "llm",
        "config": {"model": MODEL, "prompt": "{{#it_1.item#}}"},
        "error_policy": {"on_error": "fail_branch"},
    }
    graph = iteration_graph(ref("start", "tags"), ref("llm", "error_message"), llm, tpl("ok"))
    data = graph.model_dump()
    data["edges"].append(link("llm", "ok", "error"))
    assert await validated(Graph.model_validate(data)) == []


async def test_loop_initial_updates_and_break_condition() -> None:
    """初值、更新的引用要和循环变量同类型；结束条件按更新后的循环变量查运算符。"""
    loop = {
        "id": "loop_1",
        "type": "loop",
        "config": {
            "variables": [
                {"name": "n", "type": "number", "initial": ref("start", "query")},
                {"name": "text", "type": "string", "initial": {"value": "a"}},
            ],
            "updates": [
                {"variable": "n", "value": ref("inner", "output")},
                {"variable": "text", "value": ref("inner", "output")},
            ],
            "break_condition": {
                "items": [{"left": ref("loop_1", "n"), "op": "contains", "right": {"value": "x"}}]
            },
        },
    }
    nodes = [
        START,
        loop,
        tpl("inner", "{{#loop_1.text#}}{{#loop_1.n#}}", parent_id="loop_1"),
        {**ANSWER, "config": {"text": "{{#loop_1.text#}}{{#loop_1.iterations#}}"}},
    ]
    edges = [link("start", "loop_1"), link("loop_1", "inner", "body"), link("loop_1", "answer")]
    mismatch = {"expected": "number", "actual": "string"}
    assert await ref_issues(make("chat", nodes, edges)) == [
        (
            "OP_TYPE_MISMATCH",
            "loop_1",
            "/config/break_condition/items/0/op",
            {"op": "contains", "type": "number"},
        ),
        (
            "REF_TYPE_MISMATCH",
            "loop_1",
            "/config/updates/0/value",
            {"ref": "inner.output", **mismatch},
        ),
        (
            "REF_TYPE_MISMATCH",
            "loop_1",
            "/config/variables/0/initial",
            {"ref": "start.query", **mismatch},
        ),
    ]


async def test_aggregator_types() -> None:
    """同一组的引用要和第一个同类型；all 不能收数组。问题报在各自的引用上。"""
    groups = [
        {"name": "same", "refs": [ref("start", "query"), ref("sys", "user_name")]},
        {"name": "mixed", "refs": [ref("start", "query"), ref("start", "files")]},
        {"name": "lists", "mode": "all", "refs": [ref("start", "query"), ref("start", "files")]},
    ]
    nodes = [
        START,
        {"id": "agg", "type": "aggregator", "config": {"groups": groups}},
        {**ANSWER, "config": {"text": "{{#agg.same#}}"}},
    ]
    graph = make("chat", nodes, [link("start", "agg"), link("agg", "answer")])
    assert await ref_issues(graph) == [
        (
            "REF_TYPE_MISMATCH",
            "agg",
            "/config/groups/1/refs/1",
            {"ref": "start.files", "expected": "string", "actual": "array[file]"},
        ),
        ("REF_TYPE_MISMATCH", "agg", "/config/groups/2/refs/1", {"ref": "start.files"}),
    ]
