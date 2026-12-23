"""函数工具草稿的校验（docs/design/executor-v1.md 10.3、10.4，toolhub-v1.md 6.3）。纯函数，不读库。

- input_schema、output_schema 只用可移植子集：根是 type: object（input_schema 的根还要写
  additionalProperties: false）；每个属性都写 type，取六种之一；只能用列出的关键字，$ref、oneOf
  这类组合和引用一律不行；嵌套不超过 3 层（和 executor 的 analyze 一致：参数是第 1 层），属性
  一共不超过 50 个；
- config_schema：根是 object，每项是 string、number、integer、boolean 之一，可以带 title、
  description、default；x-secret: true 的是密钥，只能是 string、不能有 default；名字转成大写后
  不能和沙箱的基础变量重名；
- allowed_domains：规则同沙箱出口代理登记授权时的判定（function_domains.py），不能重复；
- 问题都带 JSON Pointer，相对请求体（发布时相对草稿，形状和 PUT 的请求体一样）。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from app.toolhub.admin.function_domains import checked_domain
from app.toolhub.errors import function_schema_invalid
from app.toolhub.execution.schema_run import escape_token, is_number, type_matches
from app.toolhub.function_rules import SENSITIVE_KEYWORD, env_name
from app.toolhub.function_tables import FUNCTION_SOURCE_MAX_BYTES
from app.toolhub.schemas.function_config import CONFIG_ITEMS_MAX, CONFIG_NAME_PATTERN

__all__ = [
    "CTX_PARAMETER",
    "DraftColumns",
    "Issue",
    "check_draft",
    "config_schema_issues",
    "domain_issues",
    "pointer",
    "portable_schema_issues",
]

CTX_PARAMETER = "ctx"  # 保留的参数名，不进 input_schema（10.3）
SCHEMA_DEPTH_MAX = 3
SCHEMA_PROPERTIES_MAX = 50
OBJECT = "object"
PORTABLE_TYPES = ("string", "integer", "number", "boolean", "array", OBJECT)
FORBIDDEN_KEYWORDS = frozenset(
    {
        "$ref",
        "$defs",
        "definitions",
        "oneOf",
        "anyOf",
        "allOf",
        "not",
        "if",
        "then",
        "else",
        "patternProperties",
    }
)
# 关键字 → 能用在哪些类型上；为空的哪种类型都能用
PORTABLE_KEYWORDS: Mapping[str, frozenset[str]] = {
    "type": frozenset(),
    "description": frozenset(),
    "enum": frozenset(),
    "default": frozenset(),
    "items": frozenset({"array"}),
    "maxItems": frozenset({"array"}),
    "properties": frozenset({OBJECT}),
    "required": frozenset({OBJECT}),
    "additionalProperties": frozenset({OBJECT}),
    "minimum": frozenset({"integer", "number"}),
    "maximum": frozenset({"integer", "number"}),
    "minLength": frozenset({"string"}),
    "maxLength": frozenset({"string"}),
}
CONFIG_TYPES = ("string", "number", "integer", "boolean")
CONFIG_ROOT_KEYWORDS = frozenset({"type", "properties", "required", "title", "description"})
CONFIG_ITEM_KEYWORDS = frozenset({"type", "title", "description", "default", SENSITIVE_KEYWORD})
_CONFIG_NAME = re.compile(CONFIG_NAME_PATTERN)

# 抄自 executor/runner/protocol.py 的 RESERVED_ENV_NAMES、RESERVED_ENV_PREFIXES、SCRIPT_ENV_PREFIX、
# PROXY_ENV_NAMES（第 7 节的基础变量）：后端不 import executor，两边改的时候要一起改
RESERVED_ENV_NAMES = frozenset(
    {
        "HOME",
        "PATH",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "GLIBC_TUNABLES",
    }
)
RESERVED_ENV_PREFIXES = ("PYTHON", "LD_", "AGENTPKG_")
PROXY_ENV_NAMES = frozenset(
    {"HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy"}
)

KIB = 1024
_TYPES_TEXT = "、".join(PORTABLE_TYPES)


@dataclass(frozen=True, slots=True)
class Issue:
    """一处问题：path 是相对请求体的 JSON Pointer。"""

    path: str
    message: str


def pointer(*tokens: object) -> str:
    return "".join(f"/{escape_token(token)}" for token in tokens)


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


# ---------------------------------------------------------------- 可移植子集（10.3）


class _PortableWalk:
    """深度优先走一遍 schema，问题按出现的顺序记下。"""

    def __init__(self) -> None:
        self.issues: list[Issue] = []
        self.properties = 0

    def add(self, path: str, message: str) -> None:
        self.issues.append(Issue(path, message))

    def node(self, schema: object, path: str, depth: int) -> None:
        if not isinstance(schema, Mapping):
            self.add(path, "要是一个对象")
            return
        if depth > SCHEMA_DEPTH_MAX:
            self.add(path, f"嵌套超过 {SCHEMA_DEPTH_MAX} 层")
            return
        kind = self.kind(schema, path)
        self.keywords(schema, path, kind)
        if kind == OBJECT:
            self.object_node(schema, path, depth)
        elif kind == "array" and "items" in schema:
            self.node(schema["items"], f"{path}/items", depth + 1)
        self.values(schema, path, kind)

    def kind(self, schema: Mapping[str, Any], path: str) -> str | None:
        raw = schema.get("type")
        if raw is None:
            self.add(f"{path}/type", f"要写 type：{_TYPES_TEXT} 之一")
            return None
        if not isinstance(raw, str) or raw not in PORTABLE_TYPES:
            self.add(f"{path}/type", f"只能是 {_TYPES_TEXT} 之一")
            return None
        return raw

    def keywords(self, schema: Mapping[str, Any], path: str, kind: str | None) -> None:
        for key in schema:
            where = f"{path}/{escape_token(key)}"
            kinds = PORTABLE_KEYWORDS.get(key)
            if key in FORBIDDEN_KEYWORDS:
                self.add(where, f"不能用 {key}")
            elif kinds is None:
                self.add(where, f"{key} 不在可移植子集里")
            elif kinds and kind is not None and kind not in kinds:
                self.add(where, f"{key} 不能用在 {kind} 上")
        if "description" in schema and not isinstance(schema["description"], str):
            self.add(f"{path}/description", "要是字符串")

    def object_node(self, schema: Mapping[str, Any], path: str, depth: int) -> None:
        properties = schema.get("properties", {})
        if not isinstance(properties, Mapping):
            self.add(f"{path}/properties", "要是一个对象")
            properties = {}
        self.properties += len(properties)
        for name, child in properties.items():
            self.node(child, f"{path}/properties/{escape_token(name)}", depth + 1)
        self.issues.extend(required_issues(schema, properties, path))
        if schema.get("additionalProperties", False) is not False:
            self.add(f"{path}/additionalProperties", "只能写 false")

    def values(self, schema: Mapping[str, Any], path: str, kind: str | None) -> None:
        if "enum" in schema:
            self.enum(schema["enum"], f"{path}/enum", kind)
        if "default" in schema and kind is not None and not type_matches(kind, schema["default"]):
            self.add(f"{path}/default", f"要是 {kind}")
        self.bounds(schema, path, ("minimum", "maximum"), is_number)
        self.bounds(schema, path, ("minLength", "maxLength"), _is_count)
        if "maxItems" in schema and not _is_count(schema["maxItems"]):
            self.add(f"{path}/maxItems", "要是不小于 0 的整数")

    def enum(self, raw: object, path: str, kind: str | None) -> None:
        if not isinstance(raw, list) or not raw:
            self.add(path, "要是非空数组")
            return
        for index, value in enumerate(raw):
            if kind is not None and not type_matches(kind, value):
                self.add(f"{path}/{index}", f"要是 {kind}")

    def bounds(
        self,
        schema: Mapping[str, Any],
        path: str,
        names: tuple[str, str],
        check: Callable[[object], bool],
    ) -> None:
        for name in names:
            if name in schema and not check(schema[name]):
                self.add(f"{path}/{name}", "取值不合规")
        both = all(name in schema and check(schema[name]) for name in names)
        if both and schema[names[0]] > schema[names[1]]:
            self.add(f"{path}/{names[0]}", f"不能大于 {names[1]}")


def required_issues(
    schema: Mapping[str, Any], properties: Mapping[str, Any], path: str
) -> list[Issue]:
    """required 是不重复的字符串数组，每项都在 properties 里。"""
    if "required" not in schema:
        return []
    raw = schema["required"]
    where = f"{path}/required"
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        return [Issue(where, "要是字符串数组")]
    issues = [Issue(where, "有重复的项")] if len(set(raw)) != len(raw) else []
    issues += [
        Issue(f"{where}/{index}", f"properties 里没有 {name}")
        for index, name in enumerate(raw)
        if name not in properties
    ]
    return issues


def portable_schema_issues(schema: Mapping[str, Any], path: str, *, closed: bool) -> list[Issue]:
    """closed 时根要写 additionalProperties: false（input_schema）。"""
    if schema.get("type") != OBJECT:
        return [Issue(f"{path}/type", "根要是 object")]
    walk = _PortableWalk()
    walk.node(schema, path, 0)
    if closed and schema.get("additionalProperties") is not False:
        walk.add(f"{path}/additionalProperties", "根要写 additionalProperties: false")
    if walk.properties > SCHEMA_PROPERTIES_MAX:
        walk.add(path, f"属性一共 {walk.properties} 个，最多 {SCHEMA_PROPERTIES_MAX} 个")
    return walk.issues


def _input_schema_issues(schema: Mapping[str, Any]) -> list[Issue]:
    issues = portable_schema_issues(schema, "/input_schema", closed=True)
    properties = schema.get("properties")
    if isinstance(properties, Mapping) and CTX_PARAMETER in properties:
        where = pointer("input_schema", "properties", CTX_PARAMETER)
        issues.append(Issue(where, f"{CTX_PARAMETER} 是保留的参数名，不写进 input_schema"))
    return issues


# ---------------------------------------------------------------- config_schema（10.4）


def _reserved(name: str) -> bool:
    upper = env_name(name)
    return (
        upper in RESERVED_ENV_NAMES
        or name in PROXY_ENV_NAMES
        or upper.startswith(RESERVED_ENV_PREFIXES)
    )


def _config_name_issues(name: str, path: str) -> list[Issue]:
    if _CONFIG_NAME.fullmatch(name) is None:
        return [Issue(path, f"配置项名要符合 {CONFIG_NAME_PATTERN}")]
    if _reserved(name):
        return [Issue(path, f"转成大写后是 {env_name(name)}，和沙箱的基础变量重名")]
    return []


def _config_item_issues(item: Mapping[str, Any], path: str) -> list[Issue]:
    issues = [
        Issue(f"{path}/{escape_token(key)}", f"{key} 不能用在配置项上")
        for key in item
        if key not in CONFIG_ITEM_KEYWORDS
    ]
    issues += [
        Issue(f"{path}/{key}", "要是字符串")
        for key in ("title", "description")
        if key in item and not isinstance(item[key], str)
    ]
    kind = item.get("type")
    if kind not in CONFIG_TYPES:
        return [*issues, Issue(f"{path}/type", f"只能是 {'、'.join(CONFIG_TYPES)} 之一")]
    secret = item.get(SENSITIVE_KEYWORD, False)
    if not isinstance(secret, bool):
        issues.append(Issue(f"{path}/{SENSITIVE_KEYWORD}", "要是 true 或 false"))
    elif secret:
        issues += _secret_item_issues(item, path)
    if "default" in item and not secret and not type_matches(str(kind), item["default"]):
        issues.append(Issue(f"{path}/default", f"要是 {kind}"))
    return issues


def _secret_item_issues(item: Mapping[str, Any], path: str) -> list[Issue]:
    issues = []
    if item.get("type") != "string":
        issues.append(Issue(f"{path}/type", "密钥只能是 string"))
    if "default" in item:
        issues.append(Issue(f"{path}/default", "密钥不能有默认值"))
    return issues


def config_schema_issues(schema: Mapping[str, Any], path: str = "/config_schema") -> list[Issue]:
    issues = [
        Issue(f"{path}/{escape_token(key)}", f"{key} 不能用在 config_schema 的根上")
        for key in schema
        if key not in CONFIG_ROOT_KEYWORDS
    ]
    if schema.get("type") != OBJECT:
        issues.append(Issue(f"{path}/type", "根要是 object"))
    properties = schema.get("properties", {})
    if not isinstance(properties, Mapping):
        return [*issues, Issue(f"{path}/properties", "要是一个对象")]
    if len(properties) > CONFIG_ITEMS_MAX:
        issues.append(Issue(f"{path}/properties", f"最多 {CONFIG_ITEMS_MAX} 项"))
    for name, item in properties.items():
        where = f"{path}/properties/{escape_token(name)}"
        issues += _config_name_issues(str(name), where)
        if isinstance(item, Mapping):
            issues += _config_item_issues(item, where)
        else:
            issues.append(Issue(where, "要是一个对象"))
    return issues + required_issues(schema, properties, path)


# ---------------------------------------------------------------- allowed_domains（6.3）


def domain_issues(domains: Sequence[str], *, stored: bool = False) -> tuple[list[str], list[Issue]]:
    """规范化以后的列表和问题；规范化以后重复的也算问题。

    stored 时（发布）是库里的草稿，原样判定、不再规范化：版本原样复制草稿。
    """
    normalized: list[str] = []
    issues: list[Issue] = []
    for index, raw in enumerate(domains):
        where = pointer("allowed_domains", index)
        try:
            domain = checked_domain(raw, normalize=not stored)
        except ValueError as exc:
            issues.append(Issue(where, str(exc)))
            continue
        if domain in normalized:
            issues.append(Issue(where, f"和第 {normalized.index(domain) + 1} 项重复"))
            continue
        normalized.append(domain)
    return normalized, issues


# ---------------------------------------------------------------- 整份草稿


def _source_issues(source: str) -> list[Issue]:
    if len(source.encode("utf-8")) > FUNCTION_SOURCE_MAX_BYTES:
        limit = FUNCTION_SOURCE_MAX_BYTES // KIB
        return [Issue("/source", f"代码最多 {limit} KiB（按 UTF-8 算）")]
    if not source.strip():
        return [Issue("/source", "代码不能为空")]
    return []


class DraftColumns(Protocol):
    """要校验的几项：PUT 的请求体（FunctionDraftIn），或者发布时库里的草稿行。"""

    @property
    def source(self) -> str: ...

    @property
    def input_schema(self) -> Mapping[str, Any]: ...

    @property
    def output_schema(self) -> Mapping[str, Any] | None: ...

    @property
    def config_schema(self) -> Mapping[str, Any]: ...

    @property
    def allowed_domains(self) -> Sequence[str]: ...


def draft_issues(data: DraftColumns, *, stored: bool = False) -> tuple[list[str], list[Issue]]:
    """规范化以后的 allowed_domains 和全部问题；stored 见 domain_issues。"""
    issues = _source_issues(data.source) + _input_schema_issues(data.input_schema)
    if data.output_schema is not None:
        issues += portable_schema_issues(data.output_schema, "/output_schema", closed=False)
    issues += config_schema_issues(data.config_schema)
    domains, domain_problems = domain_issues(data.allowed_domains, stored=stored)
    return domains, issues + domain_problems


def check_draft(data: DraftColumns, *, stored: bool = False) -> list[str]:
    """不合规时 400 FUNCTION_SCHEMA_INVALID；合规时返回规范化以后的 allowed_domains。

    PUT 传请求体；发布时传库里的草稿行，stored=True。
    """
    domains, issues = draft_issues(data, stored=stored)
    if issues:
        raise function_schema_invalid(issues)
    return domains
