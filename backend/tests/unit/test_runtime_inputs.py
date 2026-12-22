"""运行的输入按开始节点的声明校验（docs/design/agent-v1.md 第 3.2、8 节）。

不通过返回 400 RUN_INPUT_INVALID，detail 写明是哪个字段。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

import pytest

from app.agent.dsl import ConstValue, FieldDecl, StartNode, VarType, default_graph
from app.agent.enums import AgentKind
from app.core.errors import AppError
from app.runtime.inputs import validate_start_inputs
from tests.helpers.agent_seed import make_snapshot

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


def _rejected(snapshot: Any, raw: dict[str, Any] | None) -> str:
    with pytest.raises(AppError) as caught:
        validate_start_inputs(snapshot, raw)
    assert caught.value.status_code == HTTPStatus.BAD_REQUEST
    assert caught.value.code == "RUN_INPUT_INVALID"
    return str(caught.value.detail)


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
