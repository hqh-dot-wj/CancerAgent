"""子流程节点的输入输出按目标版本核对（docs/design/agent-v1.md 第 28.4 节）。不查库。

- 目标的必填输入没给（键不在 inputs 里，或者是空常量：null、空白字符串）：SUBFLOW_INPUT_MISSING，
  参数 name。有默认值的必填输入不算缺：运行时用默认值（同 runtime/inputs.py）；
- 目标没有这个输入：FIELD_INVALID；
- 类型不符：引用报 REF_TYPE_MISMATCH（ref、expected、actual；引用的类型取自
  scope.available_variables，推不出来的不查），常量报 FIELD_INVALID。常量还按目标字段的
  options、max_length 查，运行时也会这样拒绝；
- output_fields 和目标的输出（名字、类型、顺序）不一致：SUBFLOW_OUTPUTS_CHANGED。

路径：输入在 /config/inputs/<名字>（RFC 6901 转义），输出在 /config/output_fields。
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import JsonValue

from app.agent.dsl import ConstValue, FieldDecl, Graph, Ref, SubflowConfig, ValueOrRef, VarType
from app.agent.dsl.conditions import const_matches
from app.agent.dsl.nodes.subflow import input_path
from app.agent.dsl.scope import VarKey, available_variables
from app.agent.enums import AgentKind
from app.agent.io_schema import AgentIo, typed_outputs
from app.agent.validation.common import Found
from app.agent.validation.report import Issue, IssueCode
from app.agent.validation.tools import OUTPUT_FIELDS_PATH

__all__ = ["subflow_io_issues"]


def _required(decl: FieldDecl) -> bool:
    return decl.required and decl.default is None


def _empty(value: ValueOrRef | None) -> bool:
    """没给，或者是空常量；引用运行时才知道有没有值，不算空。"""
    if value is None:
        return True
    if not isinstance(value, ConstValue):
        return False
    raw = value.value
    return raw is None or (isinstance(raw, str) and not raw.strip())


def _const_fits(decl: FieldDecl, raw: JsonValue) -> bool:
    if not const_matches(raw, decl.type):
        return False
    if not isinstance(raw, str):
        return True
    short_enough = decl.max_length is None or len(raw) <= decl.max_length
    return short_enough and (not decl.options or raw in decl.options)


def _value_type(
    found: Found, name: str, value: ValueOrRef, *, decl: FieldDecl, types: Mapping[VarKey, VarType]
) -> None:
    path = input_path(name)
    if isinstance(value, Ref):
        actual = types.get(value.ref)
        if actual is not None and actual != decl.type:
            params = {"ref": value.dotted, "expected": decl.type.value, "actual": actual.value}
            found.report(IssueCode.REF_TYPE_MISMATCH, path, **params)
    elif not _empty(value) and not _const_fits(decl, value.value):
        found.report(IssueCode.FIELD_INVALID, path)


def _given(
    found: Found, config: SubflowConfig, *, io: AgentIo, types: Mapping[VarKey, VarType]
) -> None:
    """配置里给了的输入：目标要有这个输入，类型要对得上。"""
    declared = {decl.name: decl for decl in io.inputs}
    for name, value in config.inputs.items():
        decl = declared.get(name)
        if decl is None:
            found.report(IssueCode.FIELD_INVALID, input_path(name))
        else:
            _value_type(found, name, value, decl=decl, types=types)


def subflow_io_issues(
    graph: Graph, kind: AgentKind, *, node_id: str, config: SubflowConfig, io: AgentIo
) -> list[Issue]:
    """io 是目标版本（发布时是当前版本，回滚时是锁定的版本）的输入输出。"""
    found = Found(node_id)
    for decl in io.inputs:
        if _required(decl) and _empty(config.inputs.get(decl.name)):
            found.report(IssueCode.SUBFLOW_INPUT_MISSING, input_path(decl.name), name=decl.name)
    variables = available_variables(graph, kind, node_id)
    types = {item.key: item.type for item in variables if item.type is not None}
    _given(found, config, io=io, types=types)
    fields = [(item.name, item.type) for item in config.output_fields]
    if fields != typed_outputs(io):
        found.report(IssueCode.SUBFLOW_OUTPUTS_CHANGED, OUTPUT_FIELDS_PATH)
    return found.issues
