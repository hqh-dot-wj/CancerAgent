"""引用、类型与可信校验（docs/design/agent-v1.md 第 2.4–2.7、13.2 节）。

整图的样例在 test_agent_dsl_fixtures.py。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import CompareOp, Graph, VarType
from app.agent.dsl.conditions import operator_applies, right_type, takes_right
from app.agent.validation import Issue
from app.agent.validation.refs import check_refs

pytestmark = pytest.mark.unit

MODEL = {"model_or_route": "@default/chat"}
Found = tuple[str, str | None, str | None]


def link(source: str, target: str, handle: str = "out") -> dict[str, str]:
    return {"source": source, "source_handle": handle, "target": target}


def make(
    kind: str,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, str]],
    conversation_variables: list[dict[str, Any]] | None = None,
) -> Graph:
    graph = {
        "dsl_version": 1,
        "kind": kind,
        "nodes": nodes,
        "edges": edges,
        "conversation_variables": conversation_variables or [],
    }
    return Graph.model_validate(graph)


def refs(graph: Graph) -> list[Issue]:
    return check_refs(graph, graph.kind)


def found(graph: Graph) -> list[Found]:
    return [(item.code.value, item.node_id, item.path) for item in refs(graph)]


START: dict[str, Any] = {
    "id": "start",
    "type": "start",
    "config": {
        "inputs": [
            {"name": "amount", "type": "number"},
            {"name": "tags", "type": "array[string]"},
            {"name": "flag", "type": "boolean"},
        ]
    },
}
CONV = [
    {"name": "topic", "type": "string"},
    {"name": "ids", "type": "array[string]"},
    {"name": "count", "type": "number"},
]
KB = {"id": "kb", "type": "knowledge_retrieval", "config": {"query": "q", "kb_ids": ["kb_1"]}}


def tpl(node_id: str, text: str) -> dict[str, Any]:
    return {"id": node_id, "type": "template", "config": {"template": text}}


def llm(node_id: str = "llm", **config: Any) -> dict[str, Any]:
    return {"id": node_id, "type": "llm", "config": {"model": MODEL, "prompt": "p", **config}}


def agent(**config: Any) -> dict[str, Any]:
    return {"id": "agent", "type": "agent", "config": {"model": MODEL, "query": "q", **config}}


def answer(text: str, node_id: str = "answer") -> dict[str, Any]:
    return {"id": node_id, "type": "answer", "config": {"text": text}}


def line(*nodes: dict[str, Any], kind: str = "chat") -> Graph:
    """start 之后依次相连，带会话变量（对话型）。"""
    all_nodes = [START, *nodes]
    edges = [link(a["id"], b["id"]) for a, b in zip(all_nodes, all_nodes[1:], strict=False)]
    return make(kind, all_nodes, edges, CONV if kind == "chat" else None)


# ---------------------------------------------------------------- 存在与上游


def test_clean_graph_has_no_issues() -> None:
    graph = line(
        KB,
        llm(prompt="{{#start.query#}}", context={"ref": ["kb", "result"]}),
        answer("{{#llm.text#}}"),
    )
    assert refs(graph) == []


def test_template_refs_must_exist_and_be_upstream() -> None:
    prompt = "{{#start.query#}}{{#side.output#}}{{#answer.text#}}{{#ghost.x#}}{{#kb.nothing#}}"
    nodes = [START, KB, llm(prompt=prompt), tpl("side", "x"), answer("{{#llm.text#}}")]
    edges = [
        link("start", "kb"),
        link("kb", "llm"),
        link("llm", "answer"),
        link("start", "side"),
        link("side", "answer"),
    ]
    issues = refs(make("chat", nodes, edges, CONV))
    assert [(item.code.value, item.path, item.params) for item in issues] == [
        ("REF_NOT_UPSTREAM", "/config/prompt", {"ref": "side.output"}),
        ("REF_NOT_FOUND", "/config/prompt", {"ref": "answer.text"}),
        ("REF_NOT_FOUND", "/config/prompt", {"ref": "ghost.x"}),
        ("REF_NOT_FOUND", "/config/prompt", {"ref": "kb.nothing"}),
    ]


def test_downstream_refs_are_not_upstream() -> None:
    graph = line(
        tpl("first", "{{#second.output#}}"), tpl("second", "x"), answer("{{#first.output#}}")
    )
    assert found(graph) == [("REF_NOT_UPSTREAM", "first", "/config/template")]


def test_a_node_cannot_reference_its_own_outputs() -> None:
    graph = line(tpl("tpl_1", "{{#tpl_1.output#}}"), answer("x"))
    assert found(graph) == [("REF_NOT_UPSTREAM", "tpl_1", "/config/template")]


def test_task_graphs_have_no_conversation_variables() -> None:
    nodes = [START, tpl("tpl_1", "{{#conv.topic#}}{{#start.query#}}{{#start.amount#}}")]
    graph = make("task", nodes, [link("start", "tpl_1")], CONV)
    assert [(item.code.value, item.params) for item in refs(graph)] == [
        ("REF_NOT_FOUND", {"ref": "conv.topic"}),
        ("REF_NOT_FOUND", {"ref": "start.query"}),
    ]


def test_end_output_refs() -> None:
    """结构正确的任务型图里，别的节点都在唯一的结束节点上游，只会有不存在的引用。"""
    end = {
        "id": "end",
        "type": "end",
        "config": {
            "outputs": [
                {"name": "a", "value": {"ref": ["tpl_1", "output"]}},
                {"name": "b", "value": {"ref": ["start", "nothing"]}},
            ]
        },
    }
    graph = line(tpl("tpl_1", "x"), end, kind="task")
    assert found(graph) == [("REF_NOT_FOUND", "end", "/config/outputs/1/value")]


# ---------------------------------------------------------------- 可信


def test_only_sys_in_system_prompts_and_instructions() -> None:
    classifier = {
        "id": "cls",
        "type": "question_classifier",
        "config": {
            "model": MODEL,
            "query": "{{#start.query#}}",
            "classes": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}],
            "instruction": "{{#sys.today#}}{{#start.query#}}",
        },
    }
    extractor = {
        "id": "ext",
        "type": "parameter_extractor",
        "config": {
            "model": MODEL,
            "query": "{{#start.query#}}",
            "parameters": [{"name": "city"}],
            "instruction": "{{#conv.topic#}}",
        },
    }
    graph = line(
        agent(system_prompt="{{#sys.user_name#}}{{#start.query#}}{{#ghost.x#}}{{#sys.nope#}}"),
        llm(system_prompt="{{#agent.text#}}"),
        classifier,
        extractor,
        answer("x"),
    )
    issues = refs(graph)
    assert [(item.code.value, item.node_id, item.path, item.params) for item in issues] == [
        ("REF_UNTRUSTED", "agent", "/config/system_prompt", {"ref": "start.query"}),
        ("REF_UNTRUSTED", "agent", "/config/system_prompt", {"ref": "ghost.x"}),
        ("REF_NOT_FOUND", "agent", "/config/system_prompt", {"ref": "sys.nope"}),
        ("REF_UNTRUSTED", "llm", "/config/system_prompt", {"ref": "agent.text"}),
        ("REF_UNTRUSTED", "cls", "/config/instruction", {"ref": "start.query"}),
        ("REF_UNTRUSTED", "ext", "/config/instruction", {"ref": "conv.topic"}),
    ]


def test_user_facing_templates_may_use_untrusted_variables() -> None:
    knowledge = {
        "kb_ids": ["kb_1"],
        "query": "{{#conv.topic#}}",
        "no_hit_policy": {"mode": "allow_model"},
    }
    graph = line(
        agent(query="{{#start.query#}}{{#conv.topic#}}", knowledge=knowledge),
        answer("{{#agent.text#}}"),
    )
    assert refs(graph) == []


# ---------------------------------------------------------------- 类型


def test_templates_take_any_type_but_files() -> None:
    text = "{{#start.amount#}}{{#start.tags#}}{{#start.flag#}}{{#kb.result#}}"
    assert refs(line(KB, answer(text + "{{#sys.department_names#}}"))) == []
    graph = line(answer("{{#start.files#}}"))
    assert [(item.code.value, item.params) for item in refs(graph)] == [
        ("REF_TYPE_MISMATCH", {"ref": "start.files"})
    ]


def test_context_must_be_an_upstream_knowledge_result() -> None:
    """context 只放上游知识检索节点的 result：别的 array[object] 也不行。"""
    graph = line(
        KB,
        agent(context={"ref": ["kb", "result"]}),
        llm(context={"ref": ["agent", "citations"]}),
        llm("llm_2", context={"ref": ["start", "query"]}),
        llm("llm_3", context={"ref": ["kb_late", "result"]}),
        llm("llm_4", context={"ref": ["ghost", "result"]}),
        {**KB, "id": "kb_late"},
        answer("x"),
    )
    issues = refs(graph)
    assert [(item.code.value, item.node_id, item.path, item.params) for item in issues] == [
        ("REF_TYPE_MISMATCH", "llm", "/config/context", {"ref": "agent.citations"}),
        ("REF_TYPE_MISMATCH", "llm_2", "/config/context", {"ref": "start.query"}),
        ("REF_NOT_UPSTREAM", "llm_3", "/config/context", {"ref": "kb_late.result"}),
        ("REF_NOT_FOUND", "llm_4", "/config/context", {"ref": "ghost.result"}),
    ]


def condition_node(*cases: list[dict[str, Any]]) -> dict[str, Any]:
    """每组条件一个分支，分支 id 依次是 a、b、c。"""
    rows = [
        {"id": case_id, "condition": {"items": items}}
        for case_id, items in zip("abc", cases, strict=False)
    ]
    return {"id": "if_1", "type": "if_else", "config": {"cases": rows}}


def around(node: dict[str, Any], *handles: str) -> Graph:
    """start → node 的各出口 → answer；旁边的 late 也从 start 走到 answer，不在 node 上游。"""
    edges = [
        link("start", node["id"]),
        *(link(node["id"], "answer", handle) for handle in handles),
        link("start", "late"),
        link("late", "answer"),
    ]
    return make("chat", [START, node, tpl("late", "x"), answer("x")], edges, CONV)


def row(left: str, op: str, right: dict[str, Any] | None = None) -> dict[str, Any]:
    namespace, name = left.split(".")
    item: dict[str, Any] = {"left": {"ref": [namespace, name]}, "op": op}
    if right is not None:
        item["right"] = right
    return item


def test_condition_operators_and_right_types() -> None:
    first = [
        row("start.amount", "contains", {"value": 1}),
        row("start.amount", "gt", {"value": "1"}),
        row("start.amount", "ge", {"ref": ["conv", "count"]}),
        row("start.tags", "contains", {"ref": ["start", "amount"]}),
        row("start.tags", "contains", {"value": "x"}),
        row("start.query", "in", {"value": ["a", 1]}),
    ]
    second = [
        row("start.query", "not_in", {"ref": ["conv", "ids"]}),
        row("start.flag", "is_true"),
        row("start.flag", "eq", {"value": True}),
        row("start.files", "not_empty"),
        row("ghost.x", "eq", {"value": 1}),
        row("start.query", "eq", {"ref": ["late", "output"]}),
    ]
    issues = refs(around(condition_node(first, second), "a", "b"))
    case_a = "/config/cases/0/condition/items"
    case_b = "/config/cases/1/condition/items"
    assert [(item.code.value, item.path, item.params) for item in issues] == [
        ("OP_TYPE_MISMATCH", f"{case_a}/0/op", {"op": "contains", "type": "number"}),
        ("FIELD_INVALID", f"{case_a}/1/right", {}),
        (
            "REF_TYPE_MISMATCH",
            f"{case_a}/3/right",
            {"ref": "start.amount", "expected": "string", "actual": "number"},
        ),
        ("FIELD_INVALID", f"{case_a}/5/right", {}),
        ("OP_TYPE_MISMATCH", f"{case_b}/2/op", {"op": "eq", "type": "boolean"}),
        ("REF_NOT_FOUND", f"{case_b}/4/left", {"ref": "ghost.x"}),
        ("REF_NOT_UPSTREAM", f"{case_b}/5/right", {"ref": "late.output"}),
    ]


def assigner(*items: dict[str, Any]) -> dict[str, Any]:
    return {"id": "var_1", "type": "variable_assigner", "config": {"items": list(items)}}


def test_assignment_targets_and_value_types() -> None:
    node = assigner(
        {"variable": "nope", "op": "set", "value": {"value": "x"}},
        {"variable": "topic", "op": "append", "value": {"value": "x"}},
        {"variable": "ids", "op": "append", "value": {"value": "x"}},
        {"variable": "ids", "op": "append", "value": {"ref": ["start", "amount"]}},
        {"variable": "ids", "op": "set", "value": {"ref": ["start", "tags"]}},
        {"variable": "count", "op": "set", "value": {"value": "3"}},
        {"variable": "count", "op": "set", "value": {"ref": ["start", "query"]}},
        {"variable": "count", "op": "clear"},
        {"variable": "topic", "op": "set", "value": {"ref": ["late", "output"]}},
    )
    issues = refs(around(node, "out"))
    assert [(item.code.value, item.path, item.params) for item in issues] == [
        ("REF_NOT_FOUND", "/config/items/0/variable", {"ref": "conv.nope"}),
        ("OP_TYPE_MISMATCH", "/config/items/1/op", {"op": "append", "type": "string"}),
        (
            "REF_TYPE_MISMATCH",
            "/config/items/3/value",
            {"ref": "start.amount", "expected": "string", "actual": "number"},
        ),
        ("FIELD_INVALID", "/config/items/5/value", {}),
        (
            "REF_TYPE_MISMATCH",
            "/config/items/6/value",
            {"ref": "start.query", "expected": "number", "actual": "string"},
        ),
        ("REF_NOT_UPSTREAM", "/config/items/8/value", {"ref": "late.output"}),
    ]


# ---------------------------------------------------------------- 失败分支


def test_failure_outputs_are_only_on_the_error_side() -> None:
    failing = llm(prompt="x")
    failing["error_policy"] = {"on_error": "fail_branch"}
    nodes = [
        START,
        failing,
        tpl("tpl_err", "{{#llm.error_code#}}{{#llm.error_message#}}"),
        tpl("tpl_ok", "{{#llm.error_code#}}{{#llm.text#}}"),
        answer("x"),
    ]
    edges = [
        link("start", "llm"),
        link("llm", "tpl_err", "error"),
        link("llm", "tpl_ok"),
        link("tpl_err", "answer"),
        link("tpl_ok", "answer"),
    ]
    assert found(make("chat", nodes, edges)) == [("REF_NOT_UPSTREAM", "tpl_ok", "/config/template")]


def test_failure_outputs_need_the_fail_branch_policy() -> None:
    graph = line(llm(prompt="x"), tpl("tpl_1", "{{#llm.error_code#}}"), answer("x"))
    assert found(graph) == [("REF_NOT_FOUND", "tpl_1", "/config/template")]


# ---------------------------------------------------------------- 顺序与辅助函数


def test_issues_follow_node_order_then_path() -> None:
    graph = line(
        llm(
            prompt="{{#ghost.a#}}",
            system_prompt="{{#start.query#}}",
            context={"ref": ["start", "query"]},
        ),
        tpl("tpl_1", "{{#ghost.b#}}"),
        answer("{{#ghost.c#}}"),
    )
    assert found(graph) == [
        ("REF_TYPE_MISMATCH", "llm", "/config/context"),
        ("REF_NOT_FOUND", "llm", "/config/prompt"),
        ("REF_UNTRUSTED", "llm", "/config/system_prompt"),
        ("REF_NOT_FOUND", "tpl_1", "/config/template"),
        ("REF_NOT_FOUND", "answer", "/config/text"),
    ]
    assert refs(graph) == refs(graph)


def test_condition_helpers() -> None:
    assert not takes_right(CompareOp.EMPTY)
    assert takes_right(CompareOp.IN)
    assert operator_applies(CompareOp.CONTAINS, VarType.ARRAY_NUMBER)
    assert not operator_applies(CompareOp.GT, VarType.STRING)
    assert right_type(CompareOp.IN, VarType.STRING) == VarType.ARRAY_STRING
    assert right_type(CompareOp.IN, VarType.NUMBER) is None
    assert right_type(CompareOp.CONTAINS, VarType.ARRAY_BOOLEAN) == VarType.BOOLEAN
    assert right_type(CompareOp.CONTAINS, VarType.STRING) == VarType.STRING
    assert right_type(CompareOp.IS_TRUE, VarType.BOOLEAN) is None
    assert right_type(CompareOp.GT, VarType.STRING) is None
