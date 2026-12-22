"""运行的输入按开始节点的声明校验（docs/design/agent-v1.md 第 3.2、8 节）。

调试运行和以后的正式运行（M5）共用。不通过返回 400 RUN_INPUT_INVALID，detail 写明是哪个字段。
返回的是要存进 run.inputs 的值：填了的、以及没填但有默认值的；没填的可选字段不存，
开始节点按声明取默认值（engine/prepare.py）。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

from app.agent.dsl import FieldDecl, NodeType, Snapshot, StartNode, VarType
from app.agent.enums import AgentKind
from app.runtime.errors import run_input_invalid

__all__ = ["CHAT_FILES", "CHAT_QUERY", "validate_start_inputs"]

# 对话型开始节点固定的两个输入（第 3.2 节）
CHAT_QUERY = "query"
CHAT_FILES = "files"


def _is_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return math.isfinite(value)


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


_TYPE_CHECKS: Mapping[VarType, tuple[Callable[[Any], bool], str]] = MappingProxyType(
    {
        VarType.STRING: (lambda value: isinstance(value, str), "字符串"),
        VarType.NUMBER: (_is_number, "数字"),
        VarType.BOOLEAN: (lambda value: isinstance(value, bool), "布尔值"),
        VarType.ARRAY_STRING: (_is_string_list, "字符串数组"),
    }
)


def _declared(snapshot: Snapshot) -> list[FieldDecl]:
    start = next((node for node in snapshot.graph.nodes if node.type == NodeType.START), None)
    return list(start.config.inputs) if isinstance(start, StartNode) else []


def _label(decl: FieldDecl) -> str:
    return decl.label or decl.name


def _missing(value: Any) -> bool:
    return value is None or value == ""


def _check_string(decl: FieldDecl, value: str) -> None:
    if decl.options and value not in decl.options:
        raise run_input_invalid(f"{_label(decl)} 不在可选值里")
    if decl.max_length is not None and len(value) > decl.max_length:
        raise run_input_invalid(f"{_label(decl)} 超过 {decl.max_length} 个字符")


def _field_value(decl: FieldDecl, raw: Any) -> Any:
    if _missing(raw):
        if decl.default is not None:
            return decl.default.value
        if decl.required:
            raise run_input_invalid(f"缺少必填输入：{_label(decl)}")
        return None
    check = _TYPE_CHECKS.get(decl.type)
    if check is not None and not check[0](raw):
        raise run_input_invalid(f"{_label(decl)} 应为{check[1]}")
    if isinstance(raw, str):
        _check_string(decl, raw)
    return raw


def _chat_inputs(raw: Mapping[str, Any]) -> dict[str, Any]:
    """对话型的 query 必填；M2.1 还不能传文件，files 只接受空数组。"""
    query = raw.get(CHAT_QUERY)
    if not isinstance(query, str) or not query.strip():
        raise run_input_invalid("缺少必填输入：query")
    files = raw.get(CHAT_FILES)
    if files not in (None, []):
        raise run_input_invalid("当前版本还不能上传文件")
    return {CHAT_QUERY: query, CHAT_FILES: []}


def validate_start_inputs(snapshot: Snapshot, raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """未声明的输入一律拒绝：页面按声明生成表单，多出来的值引擎用不上。"""
    given = dict(raw or {})
    declared = _declared(snapshot)
    fixed = _chat_inputs(given) if snapshot.kind == AgentKind.CHAT else {}
    known = {decl.name for decl in declared} | set(fixed)
    unknown = sorted(set(given) - known)
    if unknown:
        raise run_input_invalid(f"未声明的输入：{'、'.join(unknown)}")
    values = {decl.name: _field_value(decl, given.get(decl.name)) for decl in declared}
    return {**fixed, **{name: value for name, value in values.items() if value is not None}}
