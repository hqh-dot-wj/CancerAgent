"""迭代、循环、聚合、子流程的取值（结构校验第 7 步，docs/design/agent-v1.md 第 3.4、28.1 节）。

只查配置本身；引用的类型在 test_agent_validation_containers.py，整图的样例在
test_agent_dsl_fixtures.py。节点不连线也能查，所以直接调 check_values。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import Graph
from app.agent.validation.ordering import sort_issues
from app.agent.validation.values import check_values

pytestmark = pytest.mark.unit

Found = list[tuple[str, str | None]]


def ref(namespace: str, name: str) -> dict[str, Any]:
    return {"ref": [namespace, name]}


def node_values(node: dict[str, Any]) -> Found:
    """只看这个节点的问题：[(code, path)]。"""
    nodes = [{"id": "start", "type": "start"}, node]
    graph = Graph.model_validate({"dsl_version": 1, "kind": "chat", "nodes": nodes})
    issues = sort_issues(graph, check_values(graph, graph.kind))
    return [(item.code.value, item.path) for item in issues if item.node_id == node["id"]]


def iteration(**config: Any) -> dict[str, Any]:
    return {"id": "it_1", "type": "iteration", "config": config}


def loop(**config: Any) -> dict[str, Any]:
    return {"id": "loop_1", "type": "loop", "config": config}


def aggregator(*groups: dict[str, Any]) -> dict[str, Any]:
    return {"id": "agg", "type": "aggregator", "config": {"groups": list(groups)}}


TWO_REFS = [ref("start", "query"), ref("sys", "user_name")]


# ---------------------------------------------------------------- 迭代


def test_iteration_needs_items_and_output() -> None:
    assert node_values(iteration()) == [
        ("FIELD_REQUIRED", "/config/items"),
        ("FIELD_REQUIRED", "/config/output"),
    ]
    assert node_values(iteration(items=ref("start", "files"), output=ref("inner", "text"))) == []


# ---------------------------------------------------------------- 循环


def test_default_loop_has_no_issues() -> None:
    """一个循环变量也不声明、不写结束条件都可以：跑到 max_iterations 为止。"""
    assert node_values(loop()) == []


def test_loop_variable_names() -> None:
    """同字段的名字；index 是容器变量、iterations 是输出，不能拿来当循环变量的名字。"""
    names = ["", "1x", "index", "iterations", "draft", "draft"]
    found = node_values(loop(variables=[{"name": name} for name in names]))
    assert found == [
        ("FIELD_REQUIRED", "/config/variables/0/name"),
        ("FIELD_INVALID", "/config/variables/1/name"),
        ("HANDLE_RESERVED", "/config/variables/2/name"),
        ("HANDLE_RESERVED", "/config/variables/3/name"),
        ("NAME_DUPLICATE", "/config/variables/5/name"),
    ]


def test_loop_variables_cannot_be_files() -> None:
    variables = [
        {"name": "one", "type": "file"},
        {"name": "many", "type": "array[file]"},
        {"name": "rows", "type": "array[object]"},
    ]
    assert node_values(loop(variables=variables)) == [
        ("FIELD_INVALID", "/config/variables/0/type"),
        ("FIELD_INVALID", "/config/variables/1/type"),
    ]


def test_loop_initial_constants_follow_the_type() -> None:
    """常量的初值要符合类型，null 也行；引用的初值由引用校验查类型。"""
    variables = [
        {"name": "n", "type": "number", "initial": {"value": "1"}},
        {"name": "s", "type": "string", "initial": {"value": None}},
        {"name": "b", "type": "boolean", "initial": ref("start", "query")},
        {"name": "nums", "type": "array[number]", "initial": {"value": [1, 2]}},
        {"name": "flags", "type": "array[boolean]", "initial": {"value": [True, None]}},
    ]
    assert node_values(loop(variables=variables)) == [
        ("FIELD_INVALID", "/config/variables/0/initial"),
        ("FIELD_INVALID", "/config/variables/4/initial"),
    ]


def test_loop_break_condition_rows() -> None:
    """同条件分支的条件；没有结束条件时为 null，不是空条件。"""
    empty = loop(break_condition={"items": []})
    assert node_values(empty) == [("FIELD_REQUIRED", "/config/break_condition/items")]
    rows = [{"op": "eq"}, {"left": ref("loop_1", "index"), "op": "empty", "right": {"value": 1}}]
    assert node_values(loop(break_condition={"items": rows})) == [
        ("FIELD_REQUIRED", "/config/break_condition/items/0/left"),
        ("FIELD_REQUIRED", "/config/break_condition/items/0/right"),
        ("FIELD_INVALID", "/config/break_condition/items/1/right"),
    ]


def test_loop_updates_name_a_declared_variable() -> None:
    variables = [{"name": "draft"}, {"name": ""}]
    updates = [
        {"variable": "", "value": ref("inner", "text")},
        {"variable": "ghost", "value": ref("inner", "text")},
        {"variable": "draft"},
        {"variable": "draft", "value": ref("inner", "text")},
    ]
    assert node_values(loop(variables=variables, updates=updates)) == [
        ("FIELD_REQUIRED", "/config/updates/0/variable"),
        ("FIELD_INVALID", "/config/updates/1/variable"),
        ("FIELD_REQUIRED", "/config/updates/2/value"),
        ("FIELD_REQUIRED", "/config/variables/1/name"),
    ]


# ---------------------------------------------------------------- 聚合


def test_aggregator_needs_a_group() -> None:
    assert node_values(aggregator()) == [("FIELD_REQUIRED", "/config/groups")]


def test_default_aggregator_needs_its_refs() -> None:
    node = {"id": "agg", "type": "aggregator"}
    assert node_values(node) == [("FIELD_REQUIRED", "/config/groups/0/refs")]


def test_aggregator_group_names_and_ref_counts() -> None:
    """组名同字段的名字；每组 2–10 个引用，上限在 schema 里。"""
    found = node_values(
        aggregator(
            {"name": "", "refs": []},
            {"name": "a b", "refs": [ref("start", "query")]},
            {"name": "text", "refs": TWO_REFS},
            {"name": "text", "mode": "all", "refs": TWO_REFS},
        )
    )
    assert found == [
        ("FIELD_REQUIRED", "/config/groups/0/name"),
        ("FIELD_REQUIRED", "/config/groups/0/refs"),
        ("FIELD_INVALID", "/config/groups/1/name"),
        ("FIELD_INVALID", "/config/groups/1/refs"),
        ("NAME_DUPLICATE", "/config/groups/3/name"),
    ]


# ---------------------------------------------------------------- 子流程


def test_subflow_needs_a_target() -> None:
    """目标存不存在、输入输出对不对在资源校验里查；output_fields 的名字同工具节点，这里不查。"""
    assert node_values({"id": "sub", "type": "subflow"}) == [("FIELD_REQUIRED", "/config/agent_id")]
    assert node_values({"id": "sub", "type": "subflow", "config": {"agent_id": " "}}) == [
        ("FIELD_REQUIRED", "/config/agent_id")
    ]
    config = {"agent_id": "agt_1", "output_fields": [{"name": "a b", "type": "string"}]}
    assert node_values({"id": "sub", "type": "subflow", "config": config}) == []


# ---------------------------------------------------------------- 引用的名字


def test_body_ref_names_are_checked_like_other_refs() -> None:
    """每轮跑完时取值的引用（body_ref_sites）也要名字合法。"""
    it_1 = iteration(items=ref("start", "files"), output=ref("inner", "bad name"))
    assert node_values(it_1) == [("FIELD_INVALID", "/config/output")]
    condition = {"items": [{"left": ref("inner", "a-b"), "op": "not_empty"}]}
    updates = [{"variable": "n", "value": ref("inner", "c d")}]
    variables = [{"name": "n", "initial": ref("start", "x y")}]
    found = node_values(loop(variables=variables, break_condition=condition, updates=updates))
    assert found == [
        ("FIELD_INVALID", "/config/break_condition/items/0/left"),
        ("FIELD_INVALID", "/config/updates/0/value"),
        ("FIELD_INVALID", "/config/variables/0/initial"),
    ]
