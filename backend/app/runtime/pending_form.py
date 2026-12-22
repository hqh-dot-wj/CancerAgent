"""人工输入的提交按表单校验（docs/design/agent-v1.md 第 3.3、5.3、9.1 节）。

- 按钮要是表单上的；values 只能有表单上的字段，多出来的键一律拒绝。
- 每个字段：没填（null、空字符串）时取表单上的默认值，没有默认值又是必填的拒绝；填了的按类型查
  （string、number、boolean、array[string]），字符串再查可选值和长度上限（这两项只用于 string）。
- 不合法返回 400 HUMAN_INPUT_INVALID：detail 写明原因，扩展成员 field 是出错的字段名，
  前端标在它下面；落不到表单字段上的（按钮不对、多出来的键）不带 field。

返回要交给节点的值：每个字段都有，没填又没有默认值的是 null。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

from app.agent.dsl import FieldDecl, VarType
from app.runtime.engine.events import PendingForm
from app.runtime.engine.pool import is_number
from app.runtime.errors import human_input_invalid

__all__ = ["form_values"]


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


_TYPE_CHECKS: Mapping[VarType, tuple[Callable[[Any], bool], str]] = MappingProxyType(
    {
        VarType.STRING: (lambda value: isinstance(value, str), "字符串"),
        VarType.NUMBER: (is_number, "数字"),
        VarType.BOOLEAN: (lambda value: isinstance(value, bool), "布尔值"),
        VarType.ARRAY_STRING: (_is_string_list, "字符串数组"),
    }
)


def _label(decl: FieldDecl) -> str:
    return decl.label or decl.name


def _missing(value: Any) -> bool:
    return value is None or value == ""


def _check_string(decl: FieldDecl, value: str) -> None:
    if decl.options and value not in decl.options:
        raise human_input_invalid(f"{_label(decl)} 不在可选值里", decl.name)
    if decl.max_length is not None and len(value) > decl.max_length:
        raise human_input_invalid(f"{_label(decl)} 超过 {decl.max_length} 个字符", decl.name)


def _field_value(decl: FieldDecl, raw: Any) -> Any:
    if _missing(raw):
        if decl.default is not None:
            return decl.default.value
        if decl.required:
            raise human_input_invalid(f"缺少必填项：{_label(decl)}", decl.name)
        return None
    check = _TYPE_CHECKS.get(decl.type)
    if check is not None and not check[0](raw):
        raise human_input_invalid(f"{_label(decl)} 应为{check[1]}", decl.name)
    if isinstance(raw, str):
        _check_string(decl, raw)
    return raw


def form_values(form: PendingForm, action_id: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """按表单校验一次提交，返回每个字段的值。"""
    if action_id not in {action.id for action in form.actions}:
        raise human_input_invalid(f"表单上没有按钮 {action_id}")
    declared = [decl for decl in form.fields if decl.name]
    unknown = sorted(set(values) - {decl.name for decl in declared})
    if unknown:
        raise human_input_invalid(f"表单上没有这些字段：{'、'.join(unknown)}")
    return {decl.name: _field_value(decl, values.get(decl.name)) for decl in declared}
