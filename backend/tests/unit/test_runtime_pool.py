"""变量池（docs/design/agent-v1.md 第 2.4、14.3 节）：类型、上限、序列化往返。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.agent.dsl import OutputDecl, VarType
from app.runtime.engine import pool as pool_module
from app.runtime.engine.context import NodeExecutionError
from app.runtime.engine.pool import RoundPool, VariablePool, value_matches
from app.runtime.enums import RunErrorCode

pytestmark = pytest.mark.unit

FILE = {"id": "f1", "name": "合同.pdf", "mime_type": "application/pdf", "size": 1024}
DECLS = (
    OutputDecl("text", VarType.STRING),
    OutputDecl("score", VarType.NUMBER),
    OutputDecl("tags", VarType.ARRAY_STRING),
)


def _invalid(error: pytest.ExceptionInfo[NodeExecutionError]) -> bool:
    return error.value.code == RunErrorCode.OUTPUT_INVALID


@pytest.mark.parametrize(
    ("value", "var_type", "expected"),
    [
        ("a", VarType.STRING, True),
        (1, VarType.STRING, False),
        (1, VarType.NUMBER, True),
        (1.5, VarType.NUMBER, True),
        (True, VarType.NUMBER, False),
        (float("nan"), VarType.NUMBER, False),
        (float("inf"), VarType.NUMBER, False),
        (False, VarType.BOOLEAN, True),
        (0, VarType.BOOLEAN, False),
        ({}, VarType.OBJECT, True),
        ([], VarType.OBJECT, False),
        (FILE, VarType.FILE, True),
        ({"id": "f1"}, VarType.FILE, False),
        (["a", "b"], VarType.ARRAY_STRING, True),
        (["a", 1], VarType.ARRAY_STRING, False),
        (["a", None], VarType.ARRAY_STRING, False),
        ("ab", VarType.ARRAY_STRING, False),
        ([1, 2.5], VarType.ARRAY_NUMBER, True),
        ([True, 1], VarType.ARRAY_NUMBER, False),
        ([True], VarType.ARRAY_BOOLEAN, True),
        ([{"a": 1}], VarType.ARRAY_OBJECT, True),
        ([FILE], VarType.ARRAY_FILE, True),
        ([{"id": "x"}], VarType.ARRAY_FILE, False),
        ([], VarType.ARRAY_FILE, True),
    ],
)
def test_values_match_declared_types(value: Any, var_type: VarType, expected: bool) -> None:
    assert value_matches(value, var_type) is expected


@pytest.mark.parametrize("var_type", list(VarType))
def test_every_type_is_nullable(var_type: VarType) -> None:
    assert value_matches(None, var_type)


def test_outputs_are_written_together_and_missing_ones_are_null() -> None:
    pool = VariablePool()
    written = pool.write_outputs("llm", {"text": "答复", "score": 0.9}, DECLS)
    assert written == {"text": "答复", "score": 0.9, "tags": None}
    assert pool.get("llm", "text") == "答复"
    assert pool.get("llm", "tags") is None
    assert pool.has("llm", "tags")


def test_unknown_output_fails_and_writes_nothing() -> None:
    pool = VariablePool()
    with pytest.raises(NodeExecutionError) as error:
        pool.write_outputs("llm", {"text": "答复", "extra": 1}, DECLS)
    assert _invalid(error)
    assert "extra" in error.value.message
    assert pool.namespace("llm") == {}


def test_type_mismatch_fails_and_writes_nothing() -> None:
    pool = VariablePool()
    with pytest.raises(NodeExecutionError) as error:
        pool.write_outputs("llm", {"text": "答复", "tags": ["a", 1]}, DECLS)
    assert _invalid(error)
    assert not pool.has("llm", "text")
    assert pool.total_bytes == 0


def test_untyped_outputs_take_any_json_value() -> None:
    pool = VariablePool()
    pool.write_outputs("end", {"result": {"嵌套": [1, None]}}, (OutputDecl("result", None),))
    assert pool.get("end", "result") == {"嵌套": [1, None]}


def test_skipped_node_outputs_are_all_null() -> None:
    pool = VariablePool()
    pool.write_skipped("llm", DECLS)
    assert pool.namespace("llm") == {"text": None, "score": None, "tags": None}


def test_pool_keeps_its_own_copy() -> None:
    pool = VariablePool()
    tags = ["a"]
    pool.write_outputs("llm", {"tags": tags}, DECLS)
    tags.append("b")
    assert pool.get("llm", "tags") == ["a"]


def test_tuples_are_stored_as_lists() -> None:
    pool = VariablePool()
    pool.write_outputs("llm", {"tags": ("a", "b")}, DECLS)
    assert pool.get("llm", "tags") == ["a", "b"]


@pytest.mark.parametrize("value", [float("nan"), object(), {1, 2}, b"bytes"])
def test_non_json_values_are_invalid(value: Any) -> None:
    pool = VariablePool()
    with pytest.raises(NodeExecutionError) as error:
        pool.write_outputs("end", {"result": value}, (OutputDecl("result", None),))
    assert _invalid(error)


def test_value_over_the_limit_is_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pool_module, "VALUE_MAX_BYTES", 10)
    pool = VariablePool()
    pool.put("sys", "small", "12345678")  # 带引号 10 字节，正好在上限上
    with pytest.raises(NodeExecutionError) as error:
        pool.put("sys", "big", "123456789")
    assert _invalid(error)
    assert not pool.has("sys", "big")


def test_pool_over_the_limit_is_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pool_module, "POOL_MAX_BYTES", 20)
    pool = VariablePool()
    pool.put("sys", "a", "12345678")
    pool.put("sys", "b", "12345678")
    with pytest.raises(NodeExecutionError) as error:
        pool.write_outputs("llm", {"text": "1"}, DECLS)
    assert _invalid(error)
    assert pool.total_bytes == 20
    assert pool.namespace("llm") == {}


def test_overwriting_a_value_replaces_its_size() -> None:
    pool = VariablePool()
    pool.put("conv", "note", "1234")
    first = pool.total_bytes
    pool.put("conv", "note", "12")
    assert pool.total_bytes == first - 2
    pool.put("conv", "note", "1234")
    assert pool.total_bytes == first


def test_size_counts_utf8_bytes() -> None:
    pool = VariablePool()
    pool.put("conv", "note", "中文")
    assert pool.total_bytes == len(json.dumps("中文", ensure_ascii=False).encode("utf-8"))


def test_state_round_trip() -> None:
    pool = VariablePool()
    pool.put("sys", "user_id", "usr_1")
    pool.put("conv", "topic", None)
    pool.write_outputs("llm", {"text": "答复", "score": 2, "tags": ["中"]}, DECLS)
    pool.write_outputs("file", {"doc": FILE}, (OutputDecl("doc", VarType.FILE),))
    state = json.loads(json.dumps(pool.to_state()))
    restored = VariablePool.from_state(state)
    assert restored.to_state() == pool.to_state()
    assert restored.total_bytes == pool.total_bytes
    assert restored.get("llm", "tags") == ["中"]
    assert restored.has("conv", "topic")


def test_restoring_checks_the_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pool_module, "POOL_MAX_BYTES", 5)
    with pytest.raises(NodeExecutionError):
        VariablePool.from_state({"sys": {"a": "123456"}})


def test_namespace_is_a_copy() -> None:
    pool = VariablePool()
    pool.put("conv", "a", 1)
    copied = pool.namespace("conv")
    copied["b"] = 2
    assert not pool.has("conv", "b")
    assert pool.namespace("missing") == {}


# ---------------------------------------------------------------- 容器一轮的那一层（M2.4）


def test_round_pool_reads_its_own_layer_first() -> None:
    base = VariablePool()
    base.put("start", "query", "问")
    base.put("iter", "output", "主图的值")
    layer = RoundPool(base, {"iter": {"item": "a", "index": 0}})
    assert layer.get("iter", "item") == "a"
    assert layer.has("iter", "index")
    # 这一层有容器的命名空间：主图里同一命名空间的值读不到
    assert layer.get("iter", "output") is None
    assert not layer.has("iter", "output")
    assert layer.get("start", "query") == "问"
    assert layer.namespace("start") == {"query": "问"}
    written = layer.write_outputs("inner", {"text": "这一轮的"}, DECLS)
    assert written["text"] == "这一轮的"
    assert layer.get("inner", "text") == "这一轮的"
    assert not base.has("inner", "text")
    assert "inner" not in base.to_state()


def test_round_pool_writes_conversation_variables_to_the_main_pool() -> None:
    base = VariablePool()
    layer = RoundPool(base)
    layer.put("conv", "topic", "新")
    assert base.get("conv", "topic") == "新"
    assert layer.get("conv", "topic") == "新"
    layer.write_skipped("inner", DECLS)
    assert layer.has("inner", "text")
    assert not base.has("inner", "text")


def test_round_pool_checks_its_own_limits() -> None:
    base = VariablePool()
    with pytest.raises(NodeExecutionError) as error:
        RoundPool(base, {"iter": {"item": "x" * (pool_module.VALUE_MAX_BYTES + 1)}})
    assert _invalid(error)
