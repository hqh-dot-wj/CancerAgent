"""去掉 pattern 的 JSON Schema 校验器（docs/design/toolhub-v1.md 4.4）。

入参（call_operation 第 2 步）和结构化结果（mcp/results.py）都用它。平台这一层只为尽早给模型
反馈结构上的错误，服务端自己还会校验输入，所以宁松勿严：

- 按 Draft 2020-12 的语义实现常用的关键字，兼容 draft-07 的写法（数组形式的 items 和
  additionalItems、definitions、dependencies）。不认识的关键字不管；
- 只解析本文档内的 $ref（"#" 和 "#/…" 的 JSON Pointer）；远程地址、相对地址、锚点、$dynamicRef
  一律当作不限制，不联网去取；
- 忽略 pattern、patternProperties、format：服务给的正则可能被构造成回溯爆炸。有 patternProperties
  时 additionalProperties 也不查：不跑正则就不知道哪些键算「额外的」；
- 有上限：schema 的嵌套和 $ref 展开最多 64 层；一次校验最多走 100000 步，超出就停，已经查出的
  问题照报，之后的不再报（按通过处理）。服务给的 schema 在同步时已限过 64 KiB、32 层（3.4）。

没用 jsonschema 库：它没有类型标注（mypy strict 下 import 报 import-untyped），
additionalProperties 的实现还会跑 patternProperties 的正则，循环引用会递归到栈溢出。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.toolhub.execution.schema_keywords import (
    check_array,
    check_number,
    check_object,
    check_string,
)
from app.toolhub.execution.schema_run import (
    NULL,
    At,
    Budget,
    Check,
    Run,
    SchemaIssue,
    canonical,
    json_shown,
    kind_of,
    resolve_ref,
    type_matches,
    type_names,
)

__all__ = [
    "ARGUMENTS_INVALID_PREFIX",
    "ISSUES_MAX",
    "WRAPPED_VALUE_KEY",
    "SchemaIssue",
    "is_object_schema",
    "issues_text",
    "schema_issues",
    "validate_arguments",
]

ISSUES_MAX = 5
WRAPPED_VALUE_KEY = "value"
ARGUMENTS_INVALID_PREFIX = "参数不合法"
# 枚举的说明最多列出这么多项
_ENUM_SHOWN_MAX = 10


def issues_text(issues: Sequence[SchemaIssue]) -> str:
    return "；".join(str(issue) for issue in issues)


# ---------------------------------------------------------------- 通用关键字


def _check_ref(run: Run, schema: Mapping[str, Any], at: At) -> None:
    ref = schema.get("$ref")
    target = resolve_ref(run.root, ref) if isinstance(ref, str) else None
    if target is not None:
        run.check(target, at.deeper())


def _check_type(run: Run, schema: Mapping[str, Any], at: At) -> None:
    kinds = type_names(schema.get("type"))
    if kinds and not any(type_matches(kind, at.instance) for kind in kinds):
        run.add(at.path, f"类型应为 {' 或 '.join(kinds)}（实际是 {kind_of(at.instance)}）")


def _check_enum(run: Run, schema: Mapping[str, Any], at: At) -> None:
    options = schema.get("enum")
    if not isinstance(options, list) or not options:
        return
    wanted = canonical(at.instance)
    if any(canonical(option) == wanted for option in options):
        return
    listed = "、".join(json_shown(option) for option in options[:_ENUM_SHOWN_MAX])
    more = "等" if len(options) > _ENUM_SHOWN_MAX else ""
    run.add(at.path, f"取值应为 {listed}{more} 之一")


def _check_const(run: Run, schema: Mapping[str, Any], at: At) -> None:
    if "const" in schema and canonical(schema["const"]) != canonical(at.instance):
        run.add(at.path, f"取值应为 {json_shown(schema['const'])}")


def _subschemas(raw: object) -> list[object]:
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, Mapping | bool)]


def _check_all_of(run: Run, schema: Mapping[str, Any], at: At) -> None:
    for sub in _subschemas(schema.get("allOf")):
        run.check(sub, at.deeper())


def _check_any_of(run: Run, schema: Mapping[str, Any], at: At) -> None:
    subs = _subschemas(schema.get("anyOf"))
    if subs and not any(run.probe(sub, at.deeper()) for sub in subs):
        run.add(at.path, "不符合 anyOf 里的任何一种结构")


def _check_one_of(run: Run, schema: Mapping[str, Any], at: At) -> None:
    subs = _subschemas(schema.get("oneOf"))
    if not subs:
        return
    matched = sum(1 for sub in subs if run.probe(sub, at.deeper()))
    if matched != 1:
        run.add(at.path, f"要恰好符合 oneOf 里的一种结构（符合了 {matched} 种）")


def _check_not(run: Run, schema: Mapping[str, Any], at: At) -> None:
    sub = schema.get("not")
    if isinstance(sub, Mapping | bool) and run.probe(sub, at.deeper()):
        run.add(at.path, "不能符合 not 排除的结构")


def _check_conditional(run: Run, schema: Mapping[str, Any], at: At) -> None:
    condition = schema.get("if")
    if not isinstance(condition, Mapping | bool):
        return
    branch = schema.get("then") if run.probe(condition, at.deeper()) else schema.get("else")
    if branch is not None:
        run.check(branch, at.deeper())


_CHECKS: tuple[Check, ...] = (
    _check_ref,
    _check_type,
    _check_enum,
    _check_const,
    check_object,
    check_array,
    check_string,
    check_number,
    _check_all_of,
    _check_any_of,
    _check_one_of,
    _check_not,
    _check_conditional,
)


# ---------------------------------------------------------------- 对外


def schema_issues(schema: object, instance: Any, *, limit: int = ISSUES_MAX) -> list[SchemaIssue]:
    """按 schema 校验 instance，最多返回 limit 个问题；空列表表示通过。不是 schema 的当作不限制。"""
    if not isinstance(schema, Mapping | bool):
        return []
    run = Run(schema, _CHECKS, limit=max(limit, 1), budget=Budget())
    run.check(schema, At(instance, "", 0))
    return run.issues


def validate_arguments(input_schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> str | None:
    """按操作复核过的 inputSchema 校验参数：合法返回 None，不合法返回一句说明。

    说明最多列 5 处，每处是字段路径加原因，不回显参数的取值。call_operation 返回
    TOOL_ARGUMENTS_INVALID 时的 error_message 就是它；runtime 在请用户确认前先调一次
    （架构文档 9.4：先校验参数、再确认），call_operation 里照样再校验。
    """
    issues = schema_issues(input_schema, arguments)
    if not issues:
        return None
    return f"{ARGUMENTS_INVALID_PREFIX}：{issues_text(issues)}"


def _single_type(schema: Mapping[str, Any]) -> str | None:
    """schema 的 type：写成数组时去掉 null 后只剩一种才算。"""
    raw = schema.get("type")
    if isinstance(raw, str):
        return raw
    kinds = [item for item in raw if item != NULL] if isinstance(raw, list) else []
    return kinds[0] if len(kinds) == 1 and isinstance(kinds[0], str) else None


def is_object_schema(schema: object) -> bool:
    """根是对象：type 是 object（可以带 null），或者没写 type 但有 properties。

    和 agent 的 app/agent/dsl/tool_outputs.py 同一个口径。
    """
    if not isinstance(schema, Mapping):
        return False
    kind = _single_type(schema)
    return kind == "object" or (kind is None and isinstance(schema.get("properties"), Mapping))
