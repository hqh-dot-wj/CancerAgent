"""工具节点和智能体节点所带工具的校验（docs/design/agent-v1.md 第 3.2、3.3、13.3、26 节）。

取值（结构校验第 7 步，不查库）：

- 工具节点：binding_id、operation 必填；
- 智能体节点：tool_binding_ids、skill_binding_ids 每项必填，不能重复（重复的报在后出现的那个
  上，FIELD_INVALID）。

定义（资源校验里拿到 describe_bindings 的结果以后，由 tool_resources.py 调用，不查库）：

- 必填参数没填，或填了常量 null 而参数的类型不允许 null：TOOL_ARGUMENT_MISSING，参数 argument；
- 参数的类型能从 input_schema 静态推出时（规则同 dsl/tool_outputs.py 的 var_type_of）：
  引用的类型不符报 REF_TYPE_MISMATCH（ref、expected、actual），常量不符报 FIELD_INVALID；
  integer 的常量要是整数。input_schema 写了 additionalProperties: false 时，
  多出来的参数报 FIELD_INVALID；
- timeout_ms 超过工具的单次调用上限：FIELD_INVALID；
- output_fields 和按当前已复核的输出结构重算的不一致：TOOL_OUTPUTS_CHANGED；
- 智能体节点暴露给模型的函数合计超过 64 个：TOOL_FUNCTIONS_TOO_MANY（参数 max、count）；
  智能体工具每个也算一个（M2.4）；带了技能另加三个（store-v1.md 10.2）。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from app.agent.dsl.conditions import const_matches
from app.agent.dsl.nodes import AgentNode, ToolConfig, ToolNode
from app.agent.dsl.nodes.tool import argument_path
from app.agent.dsl.scope import VarKey
from app.agent.dsl.tool_outputs import output_fields_of, var_type_of
from app.agent.dsl.types import ConstValue, Ref, ValueOrRef, VarType, element_of
from app.agent.enums import AgentKind
from app.agent.validation.common import Found, blank, require_text
from app.agent.validation.report import Issue, IssueCode, make_issue
from app.toolhub.service import SKILL_FUNCTION_NAMES, OperationDescriptor

__all__ = [
    "AGENT_FUNCTIONS_MAX",
    "BINDING_IDS_PATH",
    "BINDING_PATH",
    "OPERATION_PATH",
    "OUTPUT_FIELDS_PATH",
    "SKILL_BINDING_IDS_PATH",
    "TIMEOUT_PATH",
    "agent_binding_values",
    "functions_issue",
    "tool_definition_issues",
    "tool_values",
]

# 一个智能体节点交给模型的函数上限（第 13.3 节）
AGENT_FUNCTIONS_MAX = 64
BINDING_IDS_PATH = "/config/tool_binding_ids"
SKILL_BINDING_IDS_PATH = "/config/skill_binding_ids"
BINDING_PATH = "/config/binding_id"
OPERATION_PATH = "/config/operation"
TIMEOUT_PATH = "/config/timeout_ms"
OUTPUT_FIELDS_PATH = "/config/output_fields"
_NULL = "null"
_INTEGER = "integer"


# ---------------------------------------------------------------- 取值


def tool_values(config: ToolConfig, kind: AgentKind, found: Found) -> None:
    require_text(found, BINDING_PATH, config.binding_id)
    require_text(found, OPERATION_PATH, config.operation)


def agent_binding_values(found: Found, base: str, binding_ids: Sequence[str]) -> None:
    seen: set[str] = set()
    for index, binding_id in enumerate(binding_ids):
        path = f"{base}/{index}"
        if blank(binding_id):
            found.report(IssueCode.FIELD_REQUIRED, path)
        elif binding_id in seen:
            found.report(IssueCode.FIELD_INVALID, path)
        seen.add(binding_id)


# ---------------------------------------------------------------- 定义


def functions_issue(
    node: AgentNode, described: Mapping[str, Sequence[OperationDescriptor]]
) -> Issue | None:
    """按绑定去重后数可调用的操作：每项操作是给模型的一个函数；每个智能体工具也是一个（M2.4）；
    技能不论几个，合起来是三个函数。"""
    bindings = dict.fromkeys(node.config.tool_binding_ids)
    count = sum(len(described.get(binding_id, ())) for binding_id in bindings)
    count += len(node.config.agent_tools)
    if node.config.skill_binding_ids:
        count += len(SKILL_FUNCTION_NAMES)
    if count <= AGENT_FUNCTIONS_MAX:
        return None
    params = {"max": AGENT_FUNCTIONS_MAX, "count": count}
    return make_issue(
        IssueCode.TOOL_FUNCTIONS_TOO_MANY, node_id=node.id, path=BINDING_IDS_PATH, params=params
    )


def tool_definition_issues(
    node: ToolNode,
    descriptor: OperationDescriptor,
    types: Mapping[VarKey, VarType | None],
) -> list[Issue]:
    """types 是这个节点能引用的变量的类型（scope.available_variables），查引用参数的类型用。"""
    found = Found(node.id)
    config = node.config
    schema = descriptor.input_schema
    properties = _properties(schema)
    missing = _missing_arguments(found, config.arguments, schema, properties)
    for name, value in config.arguments.items():
        if name not in missing:
            _argument_type(found, name, value, schema=properties.get(name), types=types)
    if schema.get("additionalProperties") is False:
        _extra_arguments(found, config.arguments, properties)
    if config.timeout_ms is not None and config.timeout_ms > descriptor.timeout_ms:
        found.report(IssueCode.FIELD_INVALID, TIMEOUT_PATH)
    if list(config.output_fields) != list(output_fields_of(descriptor.output_schema)):
        found.report(IssueCode.TOOL_OUTPUTS_CHANGED, OUTPUT_FIELDS_PATH)
    return found.issues


def _properties(schema: Mapping[str, Any]) -> Mapping[str, Any]:
    properties = schema.get("properties")
    return properties if isinstance(properties, Mapping) else {}


def _missing_arguments(
    found: Found,
    arguments: Mapping[str, ValueOrRef],
    schema: Mapping[str, Any],
    properties: Mapping[str, Any],
) -> set[str]:
    """必填参数里没填的；常量 null 照原样传给工具，类型不允许 null 时也算没填。"""
    required = schema.get("required")
    names = required if isinstance(required, list) else []
    missing: set[str] = set()
    for name in filter(_is_text, names):
        value = arguments.get(name)
        if value is None or (_is_null(value) and not _nullable(properties.get(name))):
            found.report(IssueCode.TOOL_ARGUMENT_MISSING, argument_path(name), argument=name)
            missing.add(name)
    return missing


def _extra_arguments(
    found: Found, arguments: Mapping[str, ValueOrRef], properties: Mapping[str, Any]
) -> None:
    for name in arguments:
        if name not in properties:
            found.report(IssueCode.FIELD_INVALID, argument_path(name))


def _is_text(value: object) -> bool:
    return isinstance(value, str)


def _argument_type(
    found: Found,
    name: str,
    value: ValueOrRef,
    *,
    schema: object,
    types: Mapping[VarKey, VarType | None],
) -> None:
    """类型推不出来的参数不查；引用取到 null 时运行时不传这个参数，由工具按可选处理。"""
    expected = var_type_of(schema)
    if expected is None:
        return
    path = argument_path(name)
    if isinstance(value, Ref):
        actual = types.get(value.ref)
        if actual is not None and actual != expected:
            params = {"ref": value.dotted, "expected": expected.value, "actual": actual.value}
            found.report(IssueCode.REF_TYPE_MISMATCH, path, **params)
    elif not _const_fits(value, expected, schema):
        found.report(IssueCode.FIELD_INVALID, path)


def _is_null(value: ValueOrRef) -> bool:
    return isinstance(value, ConstValue) and value.value is None


def _type_names(schema: object) -> Collection[str]:
    if not isinstance(schema, Mapping):
        return ()
    raw = schema.get("type")
    if isinstance(raw, str):
        return (raw,)
    return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else ()


def _nullable(schema: object) -> bool:
    return _NULL in _type_names(schema)


def _const_fits(value: ConstValue, expected: VarType, schema: object) -> bool:
    raw = value.value
    if raw is None:
        return _nullable(schema)
    if not const_matches(raw, expected):
        return False
    if element_of(expected) is None:
        return _integral(raw, schema)
    items = schema.get("items") if isinstance(schema, Mapping) else None
    return not isinstance(raw, list) or all(_integral(item, items) for item in raw)


def _integral(raw: object, schema: object) -> bool:
    """integer 的常量要是整数；1.0 这样的按 JSON Schema 也算整数。"""
    if _INTEGER not in _type_names(schema) or not isinstance(raw, float):
        return True
    return raw.is_integer()
