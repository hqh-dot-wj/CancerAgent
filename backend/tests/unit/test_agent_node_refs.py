"""节点用到的变量（docs/design/agent-v1.md 第 17 节「单节点试跑」）。

按配置里第一次出现的顺序、同一个变量只列一次；类型和来源按这个节点能引用的变量给，
引用了用不了的变量时按命名空间推来源，推不出的类型为 None。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import Graph, VarType
from app.agent.dsl.node_refs import NodeRef, node_ref_keys, used_variables
from app.agent.dsl.scope import nodes_by_id
from app.agent.enums import AgentKind

pytestmark = pytest.mark.unit


def link(source: str, target: str, handle: str = "out") -> dict[str, str]:
    return {"source": source, "source_handle": handle, "target": target}


def make(kind: str, nodes: list[dict[str, Any]], edges: list[dict[str, str]]) -> Graph:
    return Graph.model_validate(
        {
            "dsl_version": 1,
            "kind": kind,
            "nodes": nodes,
            "edges": edges,
            "conversation_variables": [{"name": "topic", "type": "string"}],
        }
    )


KB = {"id": "kb", "type": "knowledge_retrieval", "config": {"query": "{{#start.query#}}"}}
LLM = {
    "id": "llm",
    "type": "llm",
    "config": {
        # 按字段的声明顺序 system_prompt、prompt、context；kb.result 在 prompt 里先出现
        "context": {"ref": ["kb", "result"]},
        "prompt": "{{#start.query#}}{{#kb.result#}}{{#conv.topic#}}{{#start.query#}}",
        "system_prompt": "你好，{{#sys.user_name#}}",
    },
}


def chat_graph() -> Graph:
    return make(
        "chat",
        [{"id": "start", "type": "start"}, KB, LLM],
        [link("start", "kb"), link("kb", "llm")],
    )


def refs_of(graph: Graph, node_id: str) -> list[tuple[str, VarType | None, str]]:
    return [
        (item.dotted, item.type, item.source) for item in used_variables(graph, graph.kind, node_id)
    ]


def test_refs_follow_the_config_order_and_list_each_variable_once() -> None:
    assert refs_of(chat_graph(), "llm") == [
        ("sys.user_name", VarType.STRING, "sys"),
        ("start.query", VarType.STRING, "start"),
        ("kb.result", VarType.ARRAY_OBJECT, "node"),
        ("conv.topic", VarType.STRING, "conv"),
    ]


def test_condition_refs_go_case_by_case_left_before_right() -> None:
    def item(left: str, right: str) -> dict[str, Any]:
        return {"left": {"ref": ["start", left]}, "op": "eq", "right": {"ref": ["start", right]}}

    check = {
        "id": "check",
        "type": "if_else",
        "config": {
            "cases": [
                {"id": "a", "condition": {"items": [item("b", "a"), item("c", "b")]}},
                {"id": "b", "condition": {"items": [item("d", "a")]}},
            ]
        },
    }
    start = {
        "id": "start",
        "type": "start",
        "config": {"inputs": [{"name": name, "type": "string"} for name in "abcd"]},
    }
    graph = make("task", [start, check], [link("start", "check")])
    keys = node_ref_keys(nodes_by_id(graph)["check"])
    assert keys == (("start", "b"), ("start", "a"), ("start", "c"), ("start", "d"))


def test_unusable_refs_keep_their_place_with_a_guessed_source() -> None:
    """草稿还有问题时也能列：不存在的类型为 None，不在上游的类型取图里声明的。"""
    late = {"id": "late", "type": "template", "config": {"template": "{{#llm.text#}}"}}
    early = {
        "id": "early",
        "type": "template",
        "config": {"template": "{{#late.output#}}{{#ghost.text#}}{{#sys.nope#}}{{#conv.gone#}}"},
    }
    graph = make(
        "chat",
        [{"id": "start", "type": "start"}, KB, LLM, early, late],
        [link("start", "kb"), link("kb", "llm"), link("start", "early"), link("llm", "late")],
    )
    assert refs_of(graph, "early") == [
        ("late.output", VarType.STRING, "node"),
        ("ghost.text", None, "node"),
        ("sys.nope", None, "sys"),
        ("conv.gone", None, "conv"),
    ]


def test_nodes_without_refs_and_unknown_nodes() -> None:
    graph = chat_graph()
    assert used_variables(graph, AgentKind.CHAT, "start") == ()
    with pytest.raises(KeyError):
        used_variables(graph, AgentKind.CHAT, "missing")


def test_end_outputs_typed_like_what_they_reference() -> None:
    template = {"id": "t", "type": "template", "config": {"template": "{{#start.topic#}}"}}
    end = {
        "id": "end",
        "type": "end",
        "config": {"outputs": [{"name": "summary", "value": {"ref": ["t", "output"]}}]},
    }
    start = {
        "id": "start",
        "type": "start",
        "config": {"inputs": [{"name": "topic", "type": "string"}]},
    }
    graph = make("task", [start, template, end], [link("start", "t"), link("t", "end")])
    assert used_variables(graph, AgentKind.TASK, "end") == (
        NodeRef("t", "output", VarType.STRING, "node"),
    )
    assert used_variables(graph, AgentKind.TASK, "t")[0].dotted == "start.topic"
