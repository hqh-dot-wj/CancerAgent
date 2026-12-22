"""容器用到的变量（docs/design/agent-v1.md 第 17、28.1 节）。

单节点试跑的表单和 node_inputs 的校验用。

容器连同内部一起试跑：用到的是它自己的引用（含每轮跑完时取值的 body_ref_sites），再按图里的顺序
加上容器内各节点指向容器外的引用；容器内节点的输出和容器变量由这次运行自己产生，不算。
容器内的节点不能单独试跑，按不在图里处理（KeyError，接口回 404）。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import Graph, VarType
from app.agent.dsl.node_refs import node_ref_keys, used_variables
from app.agent.dsl.scope import nodes_by_id
from app.agent.enums import AgentKind

pytestmark = pytest.mark.unit


def link(source: str, target: str, handle: str = "out") -> dict[str, str]:
    return {"source": source, "source_handle": handle, "target": target}


def ref(namespace: str, name: str) -> dict[str, Any]:
    return {"ref": [namespace, name]}


def loop_graph() -> Graph:
    """start → pre → loop_1；loop_1 里 rewrite → judge。"""
    loop = {
        "id": "loop_1",
        "type": "loop",
        "config": {
            "variables": [{"name": "draft", "type": "string", "initial": ref("start", "query")}],
            "updates": [{"variable": "draft", "value": ref("rewrite", "text")}],
            "break_condition": {
                "items": [
                    {
                        "left": ref("rewrite", "text"),
                        "op": "contains",
                        "right": ref("pre", "output"),
                    }
                ]
            },
        },
    }
    rewrite = {
        "id": "rewrite",
        "type": "llm",
        "parent_id": "loop_1",
        "config": {
            "prompt": "{{#loop_1.draft#}}{{#sys.user_name#}}{{#pre.output#}}{{#loop_1.index#}}"
        },
    }
    judge = {
        "id": "judge",
        "type": "template",
        "parent_id": "loop_1",
        "config": {"template": "{{#rewrite.text#}}{{#conv.topic#}}{{#loop_1.iterations#}}"},
    }
    nodes = [
        {"id": "start", "type": "start"},
        {"id": "pre", "type": "template", "config": {"template": "{{#start.query#}}"}},
        loop,
        rewrite,
        judge,
    ]
    edges = [
        link("start", "pre"),
        link("pre", "loop_1"),
        link("loop_1", "rewrite", "body"),
        link("rewrite", "judge"),
    ]
    graph = {
        "dsl_version": 1,
        "kind": "chat",
        "nodes": nodes,
        "edges": edges,
        "conversation_variables": [{"name": "topic", "type": "string"}],
    }
    return Graph.model_validate(graph)


def refs_of(graph: Graph, node_id: str) -> list[tuple[str, VarType | None, str]]:
    return [
        (item.dotted, item.type, item.source) for item in used_variables(graph, graph.kind, node_id)
    ]


def test_container_refs_include_the_inside_but_not_what_it_produces() -> None:
    """自己的引用按配置里的位置排（含结束条件、更新），再接上容器内节点指向外面的引用。

    容器内节点的输出（rewrite.text）和容器变量（loop_1.draft、loop_1.index）不算；loop_1 的输出
    iterations 不是容器变量，容器内引用它是个错（校验报 REF_NOT_UPSTREAM），照样列出。
    """
    assert refs_of(loop_graph(), "loop_1") == [
        ("start.query", VarType.STRING, "start"),
        ("pre.output", VarType.STRING, "node"),
        ("sys.user_name", VarType.STRING, "sys"),
        ("conv.topic", VarType.STRING, "conv"),
        ("loop_1.iterations", VarType.NUMBER, "node"),
    ]


def test_inner_nodes_cannot_run_alone() -> None:
    """填了 parent_id 的都不能单独试跑，parent_id 不合法的也一样（同调试运行）。"""
    graph = loop_graph()
    data = graph.model_dump()
    data["nodes"][1]["parent_id"] = "ghost"
    stray = Graph.model_validate(data)
    for target, node_id in ((graph, "rewrite"), (graph, "judge"), (stray, "pre")):
        with pytest.raises(KeyError):
            used_variables(target, AgentKind.CHAT, node_id)


def test_step_inputs_leave_out_the_body_refs() -> None:
    """node_ref_keys 只取 ref_sites 和模板：每轮跑完时取的值不是步骤的输入。"""
    nodes = nodes_by_id(loop_graph())
    assert node_ref_keys(nodes["loop_1"]) == (("start", "query"),)


def test_iteration_refs() -> None:
    iteration = {
        "id": "it_1",
        "type": "iteration",
        "config": {"items": ref("start", "tags"), "output": ref("inner", "output")},
    }
    inner = {
        "id": "inner",
        "type": "template",
        "parent_id": "it_1",
        "config": {"template": "{{#it_1.item#}}{{#start.lang#}}{{#it_1.index#}}"},
    }
    start = {
        "id": "start",
        "type": "start",
        "config": {"inputs": [{"name": "tags", "type": "array[string]"}, {"name": "lang"}]},
    }
    graph = Graph.model_validate(
        {
            "dsl_version": 1,
            "kind": "task",
            "nodes": [start, iteration, inner],
            "edges": [link("start", "it_1"), link("it_1", "inner", "body")],
        }
    )
    assert refs_of(graph, "it_1") == [
        ("start.tags", VarType.ARRAY_STRING, "start"),
        ("start.lang", VarType.STRING, "start"),
    ]
