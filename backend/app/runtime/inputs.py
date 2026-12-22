"""运行的输入（docs/design/agent-v1.md 第 3.2、8、17 节）。

- 开始节点的输入按声明校验，调试运行和以后的正式运行（M5）共用。返回的是要存进 run.inputs 的值：
  填了的、以及没填但有默认值的；没填的可选字段不存，开始节点按声明取默认值（engine/modes.py）。
- 单节点试跑的 node_inputs 按节点用到的变量校验。

不通过返回 400 RUN_INPUT_INVALID：detail 写明原因，扩展成员 field 是出错的字段名或键。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

from app.agent.dsl import FieldDecl, NodeType, Snapshot, StartNode, VarType
from app.agent.dsl.node_refs import NodeRef, used_variables
from app.agent.enums import AgentKind
from app.runtime.engine.context import NodeExecutionError
from app.runtime.engine.pool import VariablePool, value_matches
from app.runtime.errors import node_input_invalid, run_input_invalid

__all__ = ["CHAT_FILES", "CHAT_QUERY", "validate_node_inputs", "validate_start_inputs"]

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
        raise run_input_invalid(f"{_label(decl)} 不在可选值里", decl.name)
    if decl.max_length is not None and len(value) > decl.max_length:
        raise run_input_invalid(f"{_label(decl)} 超过 {decl.max_length} 个字符", decl.name)


def _field_value(decl: FieldDecl, raw: Any) -> Any:
    if _missing(raw):
        if decl.default is not None:
            return decl.default.value
        if decl.required:
            raise run_input_invalid(f"缺少必填输入：{_label(decl)}", decl.name)
        return None
    check = _TYPE_CHECKS.get(decl.type)
    if check is not None and not check[0](raw):
        raise run_input_invalid(f"{_label(decl)} 应为{check[1]}", decl.name)
    if isinstance(raw, str):
        _check_string(decl, raw)
    return raw


def _chat_inputs(raw: Mapping[str, Any]) -> dict[str, Any]:
    """对话型的 query 必填；M2.1 还不能传文件，files 只接受空数组。"""
    query = raw.get(CHAT_QUERY)
    if not isinstance(query, str) or not query.strip():
        raise run_input_invalid("缺少必填输入：query", CHAT_QUERY)
    files = raw.get(CHAT_FILES)
    if files not in (None, []):
        raise run_input_invalid("当前版本还不能上传文件", CHAT_FILES)
    return {CHAT_QUERY: query, CHAT_FILES: []}


def validate_start_inputs(snapshot: Snapshot, raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """未声明的输入一律拒绝：页面按声明生成表单，多出来的值引擎用不上。"""
    given = dict(raw or {})
    declared = _declared(snapshot)
    fixed = _chat_inputs(given) if snapshot.kind == AgentKind.CHAT else {}
    known = {decl.name for decl in declared} | set(fixed)
    unknown = sorted(set(given) - known)
    if unknown:
        raise run_input_invalid(f"未声明的输入：{'、'.join(unknown)}", unknown[0])
    values = {decl.name: _field_value(decl, given.get(decl.name)) for decl in declared}
    return {**fixed, **{name: value for name, value in values.items() if value is not None}}


# ---------------------------------------------------------------- 单节点试跑


def _check_node_input(used: NodeRef | None, key: str, value: Any) -> None:
    if used is None:
        raise node_input_invalid(key, f"{key} 不是这个节点用到的变量")
    if used.source == "sys":
        raise node_input_invalid(key, f"{key} 是系统变量，由服务端计算")
    if used.type is not None and not value_matches(value, used.type):
        raise node_input_invalid(key, f"{key} 应为 {used.type.value}")


def validate_node_inputs(
    snapshot: Snapshot, node_id: str, raw: Mapping[str, Any] | None
) -> dict[str, Any]:
    """键是节点用到的变量（「命名空间.名字」），sys.* 不能填；值按引用的类型校验（同变量池的
    value_matches），推不出类型的不查；null 等于没填。单值、总量的上限同变量池。

    返回要存下的值，只有填了的；会话变量填了的盖过会话里的值（engine/modes.py）。
    """
    used = {item.dotted: item for item in used_variables(snapshot.graph, snapshot.kind, node_id)}
    given = dict(raw or {})
    pool = VariablePool()
    for key in sorted(given):
        _check_node_input(used.get(key), key, given[key])
        namespace, _, name = key.partition(".")
        try:
            pool.put(namespace, name, given[key])
        except NodeExecutionError as exc:
            raise node_input_invalid(key, exc.message) from None
    return {key: value for key, value in given.items() if value is not None}
