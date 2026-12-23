"""工具中心后台接口测试的数据：字段都填全的 ORM 行（docs/design/toolhub-v1.md 第 2 节）。

内存仓储不走 ORM 的默认值，所以这里把 ID、时间、version 和各列的默认值都显式写上；同样的行也能
直接 session.add 进真实库（集成测试）。只造数据，不经服务层，不写审计。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from app.core.utils import new_prefixed_id, utcnow
from app.toolhub.enums import (
    AuthKind,
    CredentialMode,
    ReviewStatus,
    SideEffectSource,
    SyncStatus,
    ToolSource,
    ToolStatus,
    ToolType,
)
from app.toolhub.tables import (
    BINDING_ID_PREFIX,
    TOOL_ID_PREFIX,
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
    ToolOperationTable,
)

ADMIN_ID = "usr_admin"
TOOL_TIMEOUT_MS = 30_000


def definition(
    name: str,
    *,
    title: str | None = None,
    description: str = "",
    input_schema: dict[str, Any] | None = None,
    output_schema: dict[str, Any] | None = None,
    annotations: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """MCP 原样写法的操作定义（current_definition 的格式）。"""
    value: dict[str, Any] = {
        "name": name,
        "description": description,
        "inputSchema": input_schema or {"type": "object", "properties": {}},
    }
    if title is not None:
        value["title"] = title
    if output_schema is not None:
        value["outputSchema"] = output_schema
    if annotations is not None:
        value["annotations"] = annotations
    return value


def definition_hash(value: dict[str, Any]) -> str:
    """测试里的哈希：规范化写法同 2.2（键排序、紧凑、ensure_ascii=False）。"""
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def make_tool(**overrides: Any) -> InstalledToolTable:
    """启用中的 MCP 工具：bearer 认证、共享凭据。"""
    now = utcnow()
    values: dict[str, Any] = {
        "id": new_prefixed_id(TOOL_ID_PREFIX),
        "name": f"CRM {uuid.uuid4().hex[:6]}",
        "description": None,
        "type": ToolType.MCP.value,
        "source": ToolSource.MANUAL.value,
        "status": ToolStatus.ENABLED.value,
        "server_origin": "https://mcp.example.com:443",
        "server_url_enc": "v1:enc-url",
        "server_url_hint": "https://mcp.example.com/mcp",
        "auth_kind": AuthKind.BEARER.value,
        "auth_header_names": [],
        "secret_enc": "v1:enc-secret",
        "secret_hint": "Bearer sk-ab...xyz",
        "credential_mode": CredentialMode.SHARED.value,
        "timeout_ms": TOOL_TIMEOUT_MS,
        "max_concurrency": 10,
        "rate_limit_per_minute": 120,
        "sync_status": SyncStatus.OK.value,
        "sync_warnings": [],
        "sync_failures": 0,
        "created_by": ADMIN_ID,
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }
    return InstalledToolTable(**(values | overrides))


def make_operation(
    tool: InstalledToolTable,
    name: str,
    *,
    position: int = 0,
    status: ReviewStatus = ReviewStatus.APPROVED,
    **overrides: Any,
) -> ToolOperationTable:
    """一个操作。approved 的已复核定义等于当前定义；changed 的已复核定义是旧的一份。"""
    now = utcnow()
    current = overrides.pop("current_definition", None) or definition(name)
    current_hash = definition_hash(current)
    approved: dict[str, Any] | None = None
    if status == ReviewStatus.APPROVED:
        approved = current
    elif status in (ReviewStatus.CHANGED, ReviewStatus.REMOVED):
        approved = definition(name, description="旧的描述")
    values: dict[str, Any] = {
        "tool_id": tool.id,
        "name": name,
        "position": position,
        "current_definition": current,
        "current_hash": current_hash,
        "review_status": status.value,
        "enabled": True,
        "side_effect": False,
        "side_effect_source": SideEffectSource.ANNOTATION.value,
        "warnings": [],
        "first_seen_at": now,
        "last_seen_at": now,
    }
    # 没复核过的不给这几列：JSONB 列显式写 None 存成的是 JSON 的 null，不是 SQL 的 NULL
    if approved is not None:
        values |= {
            "approved_definition": approved,
            "approved_hash": definition_hash(approved),
            "approved_by": ADMIN_ID,
            "approved_at": now,
        }
    return ToolOperationTable(**(values | overrides))


def make_binding(
    tool: InstalledToolTable, agent_id: uuid.UUID, alias: str, **overrides: Any
) -> ToolBindingTable:
    now = utcnow()
    values: dict[str, Any] = {
        "id": new_prefixed_id(BINDING_ID_PREFIX),
        "agent_id": agent_id,
        "tool_id": tool.id,
        "alias": alias,
        "require_confirmation": False,
        "secret_enc": None,
        "secret_hint": None,
        "secret_hints": {},
        "config_override": {},
        "rate_limit_per_minute": None,
        "created_by": ADMIN_ID,
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }
    return ToolBindingTable(**(values | overrides))


def make_link(
    binding: ToolBindingTable, operation: str, function_name: str
) -> ToolBindingOperationTable:
    return ToolBindingOperationTable(
        binding_id=binding.id,
        operation=operation,
        agent_id=binding.agent_id,
        function_name=function_name,
        created_at=utcnow(),
    )
