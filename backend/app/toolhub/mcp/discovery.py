"""取操作列表、校验和规范化定义、算哈希（docs/design/toolhub-v1.md 2.2、3.3、3.4、3.6、3.7）。

- fetch_tools：list_tools(cache_mode="bypass") 按游标翻页取到底，最多 200 个，超出的不取；
- normalize_tools：逐个校验，不合规的不入库、记工具级警告 definition_skipped：
  名字不合 2.2 的规则或重名（invalid_name）、inputSchema 的根不是 object、schema 超过 64 KiB
  或嵌套超过 32 层、x-mcp-header 不合法（2026-07-28 的服务 SDK 已经剔除，这里对所有版本再查一遍）；
  描述超过 8000 个字符截断保存，在操作上记 description_truncated；再扫可疑提示（3.7）；
- current_definition 是 MCP 原样的字段名：name、title、description、inputSchema、outputSchema、
  annotations（camelCase），没有的字段不写；icons、_meta 不要；
- definition_hash：current_definition 键排序、无空白、ensure_ascii=False 序列化后的 SHA-256；
- initial_side_effect：side_effect = not readOnlyHint，没写就是有副作用（3.6）。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mcp import Client
from mcp.shared.inbound import find_invalid_x_mcp_header
from mcp_types import DiscoverResult, Implementation, Tool, ToolAnnotations

from app.toolhub.enums import DefinitionSkipReason, WarningCode
from app.toolhub.mcp.scanning import scan_definition, strip_invisible
from app.toolhub.tables import (
    OPERATION_NAME_MAX_LENGTH,
    OPERATION_NAME_PATTERN,
    OPERATIONS_PER_TOOL_MAX,
    RESERVED_OPERATION_NAMES,
)

__all__ = [
    "DESCRIPTION_MAX_CHARS",
    "SCHEMA_MAX_BYTES",
    "SCHEMA_MAX_DEPTH",
    "FetchedTools",
    "NormalizedOperation",
    "ServerFacts",
    "ToolListing",
    "canonical_json",
    "definition_hash",
    "fetch_tools",
    "initial_side_effect",
    "json_depth",
    "normalize_tools",
    "server_facts",
    "strip_invisible",
    "warning",
]

SCHEMA_MAX_BYTES = 64 * 1024
SCHEMA_MAX_DEPTH = 32
DESCRIPTION_MAX_CHARS = 8000
# 一直给游标、每页又很少的服务，翻到这么多页就停，按超过上限处理
LIST_PAGES_MAX = 256
# 服务自报的名字、版本只用于显示，存之前截短
SERVER_INFO_MAX_CHARS = 255
_NAME = re.compile(OPERATION_NAME_PATTERN)
_DISCOVERY_DROPPED = frozenset({"instructions", "_meta"})


@dataclass(frozen=True, slots=True)
class FetchedTools:
    tools: tuple[Tool, ...]
    truncated: bool  # 服务的操作超过 200 个，后面的没取
    ttl_ms: int | None  # 第一页的 ttlMs；服务没给（或给 0）时为空


@dataclass(frozen=True, slots=True)
class NormalizedOperation:
    name: str
    position: int  # 服务返回的顺序（只数合规的）
    definition: dict[str, Any]  # 存进 current_definition
    definition_hash: str
    side_effect: bool  # 按 annotations 给的初始值
    warnings: tuple[dict[str, Any], ...]  # 操作级提示：description_truncated、suspicious_text


@dataclass(frozen=True, slots=True)
class ToolListing:
    operations: tuple[NormalizedOperation, ...]
    warnings: tuple[dict[str, Any], ...]  # 工具级提示：too_many_operations、definition_skipped
    ttl_ms: int | None


@dataclass(frozen=True, slots=True)
class ServerFacts:
    protocol_version: str
    server_info: dict[str, str] | None  # {name, title, version}，没有的不写
    server_discovery: dict[str, Any] | None  # 2026-07-28 的 server/discover 响应；旧版服务为空


def warning(code: WarningCode, **params: str | int) -> dict[str, Any]:
    return {"code": code.value, "params": params}


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def definition_hash(definition: Mapping[str, Any]) -> str:
    """64 位小写十六进制。"""
    return hashlib.sha256(canonical_json(definition).encode("utf-8")).hexdigest()


def json_depth(value: Any, *, limit: int = SCHEMA_MAX_DEPTH) -> int:
    """对象、数组的嵌套层数（标量 0，{} 和 [] 是 1）。

    用栈遍历不递归；超过 limit 就停，返回 limit + 1。
    """
    deepest = 0
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, Mapping):
            children: Collection[Any] = node.values()
        elif isinstance(node, list):
            children = node
        else:
            continue
        if depth > limit:
            return limit + 1
        deepest = max(deepest, depth)
        stack.extend((child, depth + 1) for child in children)
    return deepest


def initial_side_effect(annotations: ToolAnnotations | None) -> bool:
    """规范里 readOnlyHint 默认 false：只有明确写了只读才默认没有副作用。"""
    return not (annotations is not None and annotations.read_only_hint is True)


async def fetch_tools(mcp_client: Client) -> FetchedTools:
    """按游标顺序翻页：每页依赖上一页给的游标，没法并发或批量取。不走 SDK 的响应缓存。"""
    tools: list[Tool] = []
    cursor: str | None = None
    ttl_ms: int | None = None
    for page_index in range(LIST_PAGES_MAX):
        page = await mcp_client.list_tools(cursor=cursor, cache_mode="bypass")
        if page_index == 0:
            ttl_ms = page.ttl_ms or None
        tools.extend(page.tools)
        cursor = page.next_cursor
        if cursor is None or len(tools) > OPERATIONS_PER_TOOL_MAX:
            break
    truncated = len(tools) > OPERATIONS_PER_TOOL_MAX or cursor is not None
    return FetchedTools(tuple(tools[:OPERATIONS_PER_TOOL_MAX]), truncated, ttl_ms)


def _info(info: Implementation | None) -> dict[str, str] | None:
    if info is None:
        return None
    values = {"name": info.name, "title": info.title, "version": info.version}
    shown = {key: value[:SERVER_INFO_MAX_CHARS] for key, value in values.items() if value}
    return shown or None


def _discovery(result: DiscoverResult | None) -> dict[str, Any] | None:
    """存下来作为下次连接的 prior_discover；instructions、_meta 用不到，不存服务给的大段文字。"""
    if result is None:
        return None
    dumped = result.model_dump(by_alias=True, mode="json", exclude_none=True)
    return {key: value for key, value in dumped.items() if key not in _DISCOVERY_DROPPED}


def server_facts(mcp_client: Client) -> ServerFacts:
    session = mcp_client.session
    return ServerFacts(
        protocol_version=mcp_client.protocol_version,
        server_info=_info(session.server_info),
        server_discovery=_discovery(session.discover_result),
    )


# ---------------------------------------------------------------- 校验与规范化


def _schema_problem(schema: Any) -> DefinitionSkipReason | None:
    """先数层数（有上限，不会被很深的结构拖住），再算大小。"""
    if json_depth(schema) > SCHEMA_MAX_DEPTH:
        return DefinitionSkipReason.SCHEMA_TOO_DEEP
    if len(canonical_json(schema).encode("utf-8")) > SCHEMA_MAX_BYTES:
        return DefinitionSkipReason.SCHEMA_TOO_LARGE
    return None


def _valid_name(name: str) -> bool:
    return _NAME.fullmatch(name) is not None and name not in RESERVED_OPERATION_NAMES


def _skip_reason(tool: Tool, seen: Collection[str]) -> DefinitionSkipReason | None:
    if not _valid_name(tool.name) or tool.name in seen:
        return DefinitionSkipReason.INVALID_NAME
    if tool.input_schema.get("type") != "object":
        return DefinitionSkipReason.INPUT_SCHEMA_NOT_OBJECT
    schemas = [tool.input_schema, *([] if tool.output_schema is None else [tool.output_schema])]
    problem = next((found for found in map(_schema_problem, schemas) if found is not None), None)
    if problem is not None:
        return problem
    if find_invalid_x_mcp_header(tool.input_schema) is not None:
        return DefinitionSkipReason.INVALID_MCP_HEADER
    return None


def _definition(tool: Tool, description: str | None) -> dict[str, Any]:
    annotations = (
        tool.annotations.model_dump(by_alias=True, mode="json", exclude_none=True)
        if tool.annotations is not None
        else None
    )
    values = {
        "name": tool.name,
        "title": tool.title,
        "description": description,
        "inputSchema": tool.input_schema,
        "outputSchema": tool.output_schema,
        "annotations": annotations or None,
    }
    return {key: value for key, value in values.items() if value is not None}


def _normalize(
    tool: Tool, position: int, *, operation_names: Collection[str], tool_names: Collection[str]
) -> NormalizedOperation:
    description = tool.description
    warnings: list[dict[str, Any]] = []
    if description is not None and len(description) > DESCRIPTION_MAX_CHARS:
        warnings.append(warning(WarningCode.DESCRIPTION_TRUNCATED, length=len(description)))
        description = description[:DESCRIPTION_MAX_CHARS]
    definition = _definition(tool, description)
    warnings.extend(
        scan_definition(
            definition, own_name=tool.name, operation_names=operation_names, tool_names=tool_names
        )
    )
    return NormalizedOperation(
        name=tool.name,
        position=position,
        definition=definition,
        definition_hash=definition_hash(definition),
        side_effect=initial_side_effect(tool.annotations),
        warnings=tuple(warnings),
    )


def _shown_name(name: str) -> str:
    """被跳过的名字可能很长或带控制字符：警告里只放截短、可见的样子。"""
    return strip_invisible(" ".join(name.split()))[:OPERATION_NAME_MAX_LENGTH]


def normalize_tools(fetched: FetchedTools, *, tool_names: Sequence[str] = ()) -> ToolListing:
    """tool_names 是别的工具的显示名，用于「提到别的工具」的可疑提示。"""
    warnings: list[dict[str, Any]] = []
    if fetched.truncated:
        warnings.append(warning(WarningCode.TOO_MANY_OPERATIONS, limit=OPERATIONS_PER_TOOL_MAX))
    kept: list[Tool] = []
    seen: set[str] = set()
    for tool in fetched.tools:
        reason = _skip_reason(tool, seen)
        if reason is not None:
            params = {"operation": _shown_name(tool.name), "reason": reason.value}
            warnings.append(warning(WarningCode.DEFINITION_SKIPPED, **params))
            continue
        seen.add(tool.name)
        kept.append(tool)
    operations = tuple(
        _normalize(tool, position, operation_names=seen, tool_names=tool_names)
        for position, tool in enumerate(kept)
    )
    return ToolListing(operations=operations, warnings=tuple(warnings), ttl_ms=fetched.ttl_ms)
