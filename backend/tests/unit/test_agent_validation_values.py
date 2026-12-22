"""取值校验（结构校验的第 7 步，docs/design/agent-v1.md 第 2.1、2.5、2.7、3.1、3.2 节）。

schema 只写上限，必填、下限、类型限定、名字的格式和重复由这里报。节点不连线也能查，
所以多数用例直接调 check_values；接进 check_structure 的顺序见 test_agent_validation_structure.py。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import (
    LLM_JSON_FIELD_TYPES,
    PARAMETER_TYPES,
    START_INPUT_TYPES,
    Graph,
    VarType,
)
from app.agent.dsl.conditions import const_matches
from app.agent.enums import AgentKind
from app.agent.validation.ordering import sort_issues
from app.agent.validation.values import check_values

pytestmark = pytest.mark.unit

MODEL = {"model_or_route": "@default/chat"}
Found = tuple[str, str | None, str | None]


def graph_of(kind: str, *nodes: dict[str, Any], **extra: Any) -> Graph:
    data = {"dsl_version": 1, "kind": kind, "nodes": [{"id": "start", "type": "start"}, *nodes]}
    return Graph.model_validate({**data, **extra})


def values(graph: Graph) -> list[Found]:
    issues = sort_issues(graph, check_values(graph, graph.kind))
    return [(item.code.value, item.node_id, item.path) for item in issues]


def node_values(node: dict[str, Any], kind: str = "chat") -> list[tuple[str, str | None]]:
    """只看这个节点的问题：[(code, path)]。"""
    found = values(graph_of(kind, node))
    return [(code, path) for code, node_id, path in found if node_id == node["id"]]


def agent(**config: Any) -> dict[str, Any]:
    return {"id": "agent", "type": "agent", "config": {"model": MODEL, "query": "q", **config}}


def llm(**config: Any) -> dict[str, Any]:
    return {"id": "llm", "type": "llm", "config": {"model": MODEL, "prompt": "p", **config}}


def start(*inputs: dict[str, Any]) -> dict[str, Any]:
    return {"id": "start", "type": "start", "config": {"inputs": list(inputs)}}


def start_values(kind: str, *inputs: dict[str, Any]) -> list[tuple[str, str | None]]:
    graph = Graph.model_validate({"dsl_version": 1, "kind": kind, "nodes": [start(*inputs)]})
    return [(code, path) for code, _, path in values(graph)]


def json_llm(*fields: dict[str, Any]) -> dict[str, Any]:
    return llm(response_format={"kind": "json", "fields": list(fields)})


def extractor(*parameters: dict[str, Any]) -> dict[str, Any]:
    config = {"model": MODEL, "query": "q", "parameters": list(parameters)}
    return {"id": "ext", "type": "parameter_extractor", "config": config}


# ---------------------------------------------------------------- 下限


def test_agent_limits_start_at_one() -> None:
    assert node_values(
        agent(limits={"max_steps": 0, "max_tool_calls": 0, "max_output_tokens": 0})
    ) == [
        ("FIELD_INVALID", "/config/limits/max_output_tokens"),
        ("FIELD_INVALID", "/config/limits/max_steps"),
        ("FIELD_INVALID", "/config/limits/max_tool_calls"),
    ]
    assert (
        node_values(agent(limits={"max_steps": 1, "max_tool_calls": 1, "max_output_tokens": 1}))
        == []
    )


def test_llm_output_tokens_start_at_one() -> None:
    assert node_values(llm(max_output_tokens=0)) == [("FIELD_INVALID", "/config/max_output_tokens")]
    assert node_values(llm(max_output_tokens=1)) == []


@pytest.mark.parametrize(
    ("kind", "turns", "ok"),
    [
        ("chat", 0, True),
        ("chat", 20, True),
        ("chat", -1, False),
        ("task", 0, True),
        ("task", 1, False),
    ],
)
def test_history_turns(kind: str, turns: int, ok: bool) -> None:
    classifier = {
        "id": "cls",
        "type": "question_classifier",
        "config": {"model": MODEL, "query": "q", "history_turns": turns},
    }
    for node in (agent(history_turns=turns), llm(history_turns=turns), classifier):
        expected = [] if ok else [("FIELD_INVALID", "/config/history_turns")]
        assert node_values(node, kind) == expected


def test_model_selection() -> None:
    model = {"model_or_route": "  ", "params": {"temperature": -0.1, "top_p": -0.1}}
    assert node_values(agent(model=model, fallback_models=["@default/chat", ""])) == [
        ("FIELD_REQUIRED", "/config/fallback_models/1"),
        ("FIELD_REQUIRED", "/config/model/model_or_route"),
        ("FIELD_INVALID", "/config/model/params/temperature"),
        ("FIELD_INVALID", "/config/model/params/top_p"),
    ]
    zero = {"model_or_route": "@default/chat", "params": {"temperature": 0, "top_p": 0}}
    assert node_values(llm(model=zero)) == []


# ---------------------------------------------------------------- 必填


def test_required_templates_ignore_surrounding_whitespace() -> None:
    nodes = [
        (agent(query=" \n"), "/config/query"),
        (llm(prompt="\t"), "/config/prompt"),
        (
            {"id": "kb", "type": "knowledge_retrieval", "config": {"kb_ids": ["kb_1"]}},
            "/config/query",
        ),
        ({"id": "tpl", "type": "template", "config": {"template": " "}}, "/config/template"),
        ({"id": "answer", "type": "answer", "config": {"text": ""}}, "/config/text"),
    ]
    for node, path in nodes:
        assert node_values(node) == [("FIELD_REQUIRED", path)], node["id"]


def test_optional_templates_may_stay_empty() -> None:
    """系统提示词、补充说明、自带检索的 query 都可以不填。"""
    knowledge = {"kb_ids": ["kb_1"], "query": "", "no_hit_policy": {"mode": "allow_model"}}
    assert node_values(agent(system_prompt="", knowledge=knowledge)) == []
    classifier = {
        "id": "cls",
        "type": "question_classifier",
        "config": {"model": MODEL, "query": "q", "instruction": ""},
    }
    assert node_values(classifier) == []


def test_knowledge_needs_bases() -> None:
    allow = {"mode": "allow_model"}
    assert node_values(agent(knowledge={"kb_ids": [], "no_hit_policy": allow})) == [
        ("FIELD_REQUIRED", "/config/knowledge/kb_ids")
    ]
    assert node_values(agent(knowledge={"kb_ids": ["kb_1"]})) == [
        ("FIELD_REQUIRED", "/config/knowledge/no_hit_policy/text")
    ]
    kb = {"id": "kb", "type": "knowledge_retrieval", "config": {"query": "q", "kb_ids": []}}
    assert node_values(kb) == [("FIELD_REQUIRED", "/config/kb_ids")]


def test_lists_that_need_at_least_one_item() -> None:
    nodes = [
        (json_llm(), "/config/response_format/fields"),
        (extractor(), "/config/parameters"),
        ({"id": "if_1", "type": "if_else"}, "/config/cases"),
        ({"id": "var_1", "type": "variable_assigner"}, "/config/items"),
    ]
    for node, path in nodes:
        assert node_values(node) == [("FIELD_REQUIRED", path)], node["id"]
    assert node_values({"id": "end", "type": "end"}, "task") == [
        ("FIELD_REQUIRED", "/config/outputs")
    ]


# ---------------------------------------------------------------- 字段声明


@pytest.mark.parametrize("var_type", list(VarType), ids=lambda item: item.value)
def test_declared_field_types_are_limited(var_type: VarType) -> None:
    """大模型的 JSON 字段、参数提取的参数、开始节点的输入各自限定类型，超出的报 FIELD_INVALID。"""
    field = {"name": "f", "type": var_type.value}
    bad_type = [("FIELD_INVALID", "/config/response_format/fields/0/type")]
    assert node_values(json_llm(field)) == ([] if var_type in LLM_JSON_FIELD_TYPES else bad_type)
    bad_type = [("FIELD_INVALID", "/config/parameters/0/type")]
    assert node_values(extractor(field)) == ([] if var_type in PARAMETER_TYPES else bad_type)
    bad_type = [("FIELD_INVALID", "/config/inputs/0/type")]
    assert start_values("chat", field) == ([] if var_type in START_INPUT_TYPES else bad_type)


def test_field_names() -> None:
    graph = graph_of(
        "chat",
        json_llm(
            {"name": ""},
            {"name": "1st"},
            {"name": "Title"},
            {"name": "text"},
            {"name": "title"},
            {"name": "title"},
        ),
    )
    issues = sort_issues(graph, check_values(graph, AgentKind.CHAT))
    base = "/config/response_format/fields"
    assert [(item.code.value, item.path, item.params) for item in issues] == [
        ("FIELD_REQUIRED", f"{base}/0/name", {}),
        ("FIELD_INVALID", f"{base}/1/name", {}),
        ("FIELD_INVALID", f"{base}/2/name", {}),
        ("HANDLE_RESERVED", f"{base}/3/name", {"name": "text"}),
        ("NAME_DUPLICATE", f"{base}/5/name", {"name": "title"}),
    ]


def test_name_with_a_trailing_newline_is_invalid() -> None:
    """NAME_RE 要整段匹配：$ 在 Python 里会匹配末尾换行符之前的位置。"""
    assert node_values(extractor({"name": "city\n"})) == [
        ("FIELD_INVALID", "/config/parameters/0/name")
    ]


@pytest.mark.parametrize("kind", ["chat", "task"])
def test_start_inputs_cannot_use_the_fixed_names(kind: str) -> None:
    assert start_values(kind, {"name": "query"}, {"name": "files"}) == [
        ("HANDLE_RESERVED", "/config/inputs/0/name"),
        ("HANDLE_RESERVED", "/config/inputs/1/name"),
    ]


def test_extractor_parameters_cannot_be_called_missing() -> None:
    assert node_values(extractor({"name": "missing"})) == [
        ("HANDLE_RESERVED", "/config/parameters/0/name")
    ]


def test_options_max_length_and_default() -> None:
    found = start_values(
        "chat",
        {"name": "n", "type": "number", "options": ["1"], "max_length": 3},
        {"name": "s", "type": "string", "max_length": 0},
        {"name": "short", "type": "string", "max_length": 2, "default": {"value": "abc"}},
        {"name": "pick", "type": "string", "options": ["a"], "default": {"value": "b"}},
        {"name": "num", "type": "number", "default": {"value": True}},
        {"name": "tags", "type": "array[string]", "default": {"value": ["a", None]}},
        {
            "name": "ok",
            "type": "string",
            "options": ["a"],
            "max_length": 1,
            "default": {"value": "a"},
        },
        {"name": "empty", "type": "string", "default": {"value": None}},
    )
    assert found == [
        ("FIELD_INVALID", "/config/inputs/0/max_length"),
        ("FIELD_INVALID", "/config/inputs/0/options"),
        ("FIELD_INVALID", "/config/inputs/1/max_length"),
        ("FIELD_INVALID", "/config/inputs/2/default"),
        ("FIELD_INVALID", "/config/inputs/3/default"),
        ("FIELD_INVALID", "/config/inputs/4/default"),
        ("FIELD_INVALID", "/config/inputs/5/default"),
    ]


# ---------------------------------------------------------------- 会话变量


def test_conversation_variables_only_in_chat() -> None:
    variables = [{"name": "Bad", "type": "string", "default": {"value": 1}}]
    graph = graph_of("task", conversation_variables=variables)
    assert values(graph) == [("FIELD_INVALID", None, "/conversation_variables")]


def test_conversation_variable_names_and_defaults() -> None:
    variables = [
        {"name": "topic", "type": "string", "default": {"value": 1}},
        {"name": "topic", "type": "string"},
        {"name": "", "type": "string"},
        {"name": "ids", "type": "array[number]", "default": {"value": [1, 2.5]}},
        {"name": "meta", "type": "object", "default": {"value": {"a": 1}}},
    ]
    assert values(graph_of("chat", conversation_variables=variables)) == [
        ("FIELD_INVALID", None, "/conversation_variables/0/default"),
        ("NAME_DUPLICATE", None, "/conversation_variables/1/name"),
        ("FIELD_REQUIRED", None, "/conversation_variables/2/name"),
    ]


# ---------------------------------------------------------------- 条件、赋值、结束


def test_condition_rows() -> None:
    left = {"ref": ["start", "query"]}
    items = [
        {"left": None, "op": None},
        {"left": left, "op": "empty", "right": {"value": "x"}},
        {"left": left, "op": "eq"},
        {"left": left, "op": "eq", "right": {"value": None}},
        {"left": {"ref": ["start", "Query"]}, "op": "not_empty"},
        {"left": left, "op": "eq", "right": {"value": ""}},
    ]
    node = {
        "id": "if_1",
        "type": "if_else",
        "config": {"cases": [{"id": "a", "condition": {"items": items}}]},
    }
    base = "/config/cases/0/condition/items"
    assert node_values(node) == [
        ("FIELD_REQUIRED", f"{base}/0/left"),
        ("FIELD_REQUIRED", f"{base}/0/op"),
        ("FIELD_INVALID", f"{base}/1/right"),
        ("FIELD_REQUIRED", f"{base}/2/right"),
        ("FIELD_REQUIRED", f"{base}/3/right"),
        ("FIELD_INVALID", f"{base}/4/left"),
    ]
    empty = {"id": "if_1", "type": "if_else", "config": {"cases": [{"id": "a"}]}}
    assert node_values(empty) == [("FIELD_REQUIRED", "/config/cases/0/condition/items")]


def test_assignment_rows() -> None:
    items = [
        {"variable": None, "value": {"value": "x"}},
        {"variable": "", "value": {"value": "x"}},
        {"variable": "Topic", "value": {"value": "x"}},
        {"variable": "topic", "op": "clear", "value": {"value": "x"}},
        {"variable": "topic", "op": "append"},
        {"variable": "topic", "op": "set", "value": {"value": None}},
        {"variable": "topic", "op": "clear"},
        {"variable": "topic", "op": "set", "value": {"ref": ["start", "query"]}},
    ]
    node = {"id": "var_1", "type": "variable_assigner", "config": {"items": items}}
    assert node_values(node) == [
        ("FIELD_REQUIRED", "/config/items/0/variable"),
        ("FIELD_REQUIRED", "/config/items/1/variable"),
        ("FIELD_INVALID", "/config/items/2/variable"),
        ("FIELD_INVALID", "/config/items/3/value"),
        ("FIELD_REQUIRED", "/config/items/4/value"),
        ("FIELD_REQUIRED", "/config/items/5/value"),
    ]


def test_end_outputs() -> None:
    outputs = [
        {"name": "text", "value": {"ref": ["agent", "text"]}},
        {"name": "text", "value": {"ref": ["agent", "Text"]}},
        {"name": "", "value": None},
    ]
    node = {"id": "end", "type": "end", "config": {"outputs": outputs}}
    assert node_values(node, "task") == [
        ("NAME_DUPLICATE", "/config/outputs/1/name"),
        ("FIELD_INVALID", "/config/outputs/1/value"),
        ("FIELD_REQUIRED", "/config/outputs/2/name"),
        ("FIELD_REQUIRED", "/config/outputs/2/value"),
    ]


def test_context_ref_name_format() -> None:
    assert node_values(agent(context={"ref": ["kb", "Result"]})) == [
        ("FIELD_INVALID", "/config/context")
    ]


# ---------------------------------------------------------------- 常量与类型


@pytest.mark.parametrize(
    ("value", "var_type", "ok"),
    [
        (None, VarType.NUMBER, True),
        (1, VarType.NUMBER, True),
        (1.5, VarType.NUMBER, True),
        (True, VarType.NUMBER, False),
        ("1", VarType.NUMBER, False),
        (False, VarType.BOOLEAN, True),
        (0, VarType.BOOLEAN, False),
        ("", VarType.STRING, True),
        ({"a": 1}, VarType.OBJECT, True),
        ([], VarType.OBJECT, False),
        ({"id": "f_1"}, VarType.FILE, True),
        ([], VarType.ARRAY_STRING, True),
        (["a", "b"], VarType.ARRAY_STRING, True),
        (["a", None], VarType.ARRAY_STRING, False),
        (["a", 1], VarType.ARRAY_STRING, False),
        ("a", VarType.ARRAY_STRING, False),
        ([1, 2.5], VarType.ARRAY_NUMBER, True),
        ([True], VarType.ARRAY_NUMBER, False),
        ([{"a": 1}], VarType.ARRAY_OBJECT, True),
    ],
)
def test_const_matches(value: Any, var_type: VarType, ok: bool) -> None:
    assert const_matches(value, var_type) is ok
