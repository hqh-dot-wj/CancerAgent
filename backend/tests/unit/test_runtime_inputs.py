"""运行的输入按开始节点的声明校验（docs/design/agent-v1.md 第 3.2、8 节），单节点试跑的
node_inputs 按节点用到的变量校验（第 17 节）。

不通过返回 400 RUN_INPUT_INVALID，detail 写明原因，扩展成员 field 是出错的字段名或键。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

import pytest

from app.agent.dsl import ConstValue, FieldDecl, StartNode, VarType, default_graph
from app.agent.enums import AgentKind
from app.core.errors import AppError
from app.runtime.engine.pool import VALUE_MAX_BYTES
from app.runtime.inputs import validate_node_inputs, validate_start_inputs
from tests.helpers.agent_seed import make_snapshot
from tests.helpers.runtime_fakes import graph_of

pytestmark = pytest.mark.unit


def _snapshot(kind: AgentKind, fields: list[FieldDecl]) -> Any:
    graph = default_graph(kind)
    nodes = [
        node.model_copy(update={"config": node.config.model_copy(update={"inputs": fields})})
        if isinstance(node, StartNode)
        else node
        for node in graph.nodes
    ]
    return make_snapshot(graph.model_copy(update={"nodes": nodes}), published_by="u")


def _caught(check: Any, *args: Any) -> AppError:
    with pytest.raises(AppError) as caught:
        check(*args)
    assert caught.value.status_code == HTTPStatus.BAD_REQUEST
    assert caught.value.code == "RUN_INPUT_INVALID"
    return caught.value


def _rejected(snapshot: Any, raw: dict[str, Any] | None) -> str:
    return str(_caught(validate_start_inputs, snapshot, raw).detail)


def _field(snapshot: Any, raw: dict[str, Any] | None) -> Any:
    return _caught(validate_start_inputs, snapshot, raw).extensions.get("field")


TOPIC = FieldDecl(name="topic", type=VarType.STRING, label="主题", required=True, max_length=5)
LEVEL = FieldDecl(name="level", type=VarType.STRING, options=["初级", "高级"])
COUNT = FieldDecl(name="count", type=VarType.NUMBER, default=ConstValue(value=3))
STRICT = FieldDecl(name="strict", type=VarType.BOOLEAN)
TAGS = FieldDecl(name="tags", type=VarType.ARRAY_STRING)


def test_chat_needs_a_query_and_no_files_yet() -> None:
    snapshot = _snapshot(AgentKind.CHAT, [])
    assert validate_start_inputs(snapshot, {"query": "你好"}) == {"query": "你好", "files": []}
    assert "query" in _rejected(snapshot, None)
    assert "query" in _rejected(snapshot, {"query": "   "})
    assert "文件" in _rejected(snapshot, {"query": "你好", "files": [{"id": "f1"}]})
    assert "extra" in _rejected(snapshot, {"query": "你好", "extra": 1})


def test_declared_fields_fill_defaults_and_drop_unfilled_optionals() -> None:
    snapshot = _snapshot(AgentKind.TASK, [TOPIC, LEVEL, COUNT, STRICT, TAGS])
    values = validate_start_inputs(snapshot, {"topic": "合同", "tags": ["a", "b"]})
    assert values == {"topic": "合同", "count": 3, "tags": ["a", "b"]}


@pytest.mark.parametrize(
    ("raw", "hint"),
    [
        ({}, "主题"),
        ({"topic": ""}, "主题"),
        ({"topic": "超过五个字符"}, "5"),
        ({"topic": "合同", "level": "中级"}, "level"),
        ({"topic": "合同", "count": True}, "数字"),
        ({"topic": "合同", "count": float("nan")}, "数字"),
        ({"topic": "合同", "strict": "yes"}, "布尔"),
        ({"topic": "合同", "tags": ["a", 1]}, "字符串数组"),
        ({"topic": 42}, "字符串"),
        ({"topic": "合同", "query": "对话型才有"}, "query"),
    ],
)
def test_task_inputs_are_checked_against_declarations(raw: dict[str, Any], hint: str) -> None:
    snapshot = _snapshot(AgentKind.TASK, [TOPIC, LEVEL, COUNT, STRICT, TAGS])
    assert hint in _rejected(snapshot, raw)


@pytest.mark.parametrize(
    ("raw", "field"),
    [
        ({}, "topic"),
        ({"topic": "合同", "count": "三"}, "count"),
        ({"topic": "合同", "zzz": 1, "aaa": 2}, "aaa"),
    ],
)
def test_start_input_errors_name_the_field(raw: dict[str, Any], field: str) -> None:
    snapshot = _snapshot(AgentKind.TASK, [TOPIC, LEVEL, COUNT, STRICT, TAGS])
    assert _field(snapshot, raw) == field


def test_chat_input_errors_name_query_or_files() -> None:
    snapshot = _snapshot(AgentKind.CHAT, [])
    assert _field(snapshot, None) == "query"
    assert _field(snapshot, {"query": "你好", "files": [{"id": "f1"}]}) == "files"


# ---------------------------------------------------------------- node_inputs


def _llm_snapshot() -> Any:
    graph = graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start"},
            {"id": "kb", "type": "knowledge_retrieval", "config": {"query": "{{#start.query#}}"}},
            {
                "id": "llm",
                "type": "llm",
                "config": {
                    "system_prompt": "{{#sys.user_name#}}",
                    "prompt": "{{#start.query#}}{{#conv.count#}}",
                    "context": {"ref": ["kb", "result"]},
                },
            },
        ],
        [("start", "kb"), ("kb", "llm")],
        conversation=[{"name": "count", "type": "number"}],
    )
    return make_snapshot(graph, published_by="u")


def _node_error(raw: dict[str, Any]) -> AppError:
    return _caught(validate_node_inputs, _llm_snapshot(), "llm", raw)


def test_node_inputs_keep_what_was_filled() -> None:
    raw = {"start.query": "报销", "conv.count": 2, "kb.result": [{"text": "制度"}]}
    assert validate_node_inputs(_llm_snapshot(), "llm", raw) == raw
    # null 等于没填
    assert validate_node_inputs(_llm_snapshot(), "llm", {"start.query": None}) == {}
    assert validate_node_inputs(_llm_snapshot(), "llm", None) == {}


@pytest.mark.parametrize(
    ("raw", "field", "hint"),
    [
        ({"start.files": []}, "start.files", "不是这个节点用到的变量"),
        ({"sys.user_name": "张三"}, "sys.user_name", "系统变量"),
        ({"conv.count": "两个"}, "conv.count", "number"),
        ({"kb.result": [None]}, "kb.result", "array[object]"),
        ({"start.query": "字" * VALUE_MAX_BYTES}, "start.query", str(VALUE_MAX_BYTES)),
    ],
)
def test_node_inputs_are_checked_against_used_variables(
    raw: dict[str, Any], field: str, hint: str
) -> None:
    error = _node_error(raw)
    assert error.extensions["field"] == field
    assert hint in str(error.detail)
