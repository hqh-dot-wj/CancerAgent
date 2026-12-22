"""绑定接口测试共用的数据：一个 CRM 工具（五种状态的操作）和一个搭建者的智能体。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from app.toolhub.enums import AuthKind, CredentialMode, ReviewStatus
from app.toolhub.tables import InstalledToolTable, ToolOperationTable
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp
from tests.helpers.toolhub_admin_seed import make_operation, make_tool

TOOL_NAME = "CRM Cloud"
ALIAS = "crm_cloud"
TOKEN = "sk-live-abcdef123456"
OTHER_TOKEN = "sk-live-zyxwvu987654"


@dataclass(frozen=True)
class Builder:
    """登录的搭建者和他名下的智能体。"""

    logged: LoggedIn
    agent_id: uuid.UUID

    @property
    def client(self) -> Any:
        return self.logged.client

    def url(self, suffix: str = "") -> str:
        return f"{API}/agents/{self.agent_id}/tool-bindings{suffix}"


def seed_tool(
    harness: ToolhubAdminApp, name: str = TOOL_NAME, **tool: Any
) -> tuple[InstalledToolTable, dict[str, ToolOperationTable]]:
    """search、update 可调用，create.order 有副作用，pending 待复核，off 被停用。"""
    row = make_tool(name=name, **tool)
    operations = {
        "search": make_operation(row, "search", position=0),
        "create.order": make_operation(row, "create.order", position=1, side_effect=True),
        "update": make_operation(row, "update", position=2),
        "pending": make_operation(row, "pending", position=3, status=ReviewStatus.PENDING),
        "off": make_operation(row, "off", position=4, enabled=False),
    }
    harness.memory.add_tool(row, *operations.values())
    return row, operations


def per_binding(auth_kind: AuthKind = AuthKind.BEARER, **tool: Any) -> dict[str, Any]:
    """per_binding 工具的列；headers 认证时请求头名是 X-Api-Key、X-Tenant。"""
    names = ["X-Api-Key", "X-Tenant"] if auth_kind == AuthKind.HEADERS else []
    return {
        "credential_mode": CredentialMode.PER_BINDING.value,
        "auth_kind": auth_kind.value,
        "auth_header_names": names,
    } | tool


async def builder_of(
    harness: ToolhubAdminApp, tool: InstalledToolTable | None = None, username: str = "builder"
) -> Builder:
    """智能体的所有者；给了工具时授给他「使用」。"""
    logged = await harness.iam.login_as(username)
    agent_id = harness.add_agent(logged.user)
    if tool is not None:
        await harness.grant_tool_use(logged.user, tool)
    return Builder(logged=logged, agent_id=agent_id)


def create_body(tool: InstalledToolTable, *operations: str, **overrides: Any) -> dict[str, Any]:
    return {"tool_id": tool.id, "enabled_operations": list(operations or ("search",))} | overrides


def bearer(token: str = TOKEN) -> dict[str, Any]:
    return {"credential": {"token": token}}
