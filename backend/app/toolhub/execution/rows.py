"""执行侧读到的行和仓储协议（docs/design/toolhub-v1.md 第 8 节，store-v1.md 7.1）。

repo/execution.py 用 SQL 实现 ExecutionRepository；单元测试换成内存实现。绑定、工具、操作直接用
ORM 行：能不能调用要和绑定接口用同一组函数判断（admin/binding_rules.py），那组函数收的就是 ORM 行。
行离开会话以后照样能读：会话工厂 expire_on_commit=False，只读会话不提交，关闭时行只是脱离会话，
已加载的列都在。执行侧只读不改这些行。白名单规则、HTTP 凭据、函数工具和包的版本只取用到的列，是
不可变的数据类。

agent_id 比较前规范成 uuid 的标准写法：仓储按 agent_id 过滤，执行侧拿到行以后再用 belongs_to
核对一遍，仓储漏了过滤也不会用到别的智能体的绑定和凭据。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app.toolhub.tables import InstalledToolTable, ToolBindingTable, ToolOperationTable

__all__ = [
    "BoundOperation",
    "BoundTool",
    "CallTarget",
    "EgressRuleRow",
    "ExecutionRepository",
    "FunctionVersionRow",
    "HttpCredentialRow",
    "PackageVersionRow",
    "belongs_to",
    "canonical_agent_id",
]


def canonical_agent_id(agent_id: str | uuid.UUID | None) -> str | None:
    """uuid 的标准写法；不是 uuid 时为 None（当作查不到）。"""
    if agent_id is None:
        return None
    if isinstance(agent_id, uuid.UUID):
        return str(agent_id)
    try:
        return str(uuid.UUID(agent_id))
    except ValueError:
        return None


def belongs_to(owner: str | uuid.UUID, agent_id: str) -> bool:
    """行上的 agent_id 是不是这个智能体；agent_id 不是 uuid 时一律不是。"""
    expected = canonical_agent_id(agent_id)
    return expected is not None and canonical_agent_id(owner) == expected


@dataclass(frozen=True, slots=True)
class BoundTool:
    binding: ToolBindingTable
    tool: InstalledToolTable


@dataclass(frozen=True, slots=True)
class BoundOperation:
    """tool_binding_operation 的一行，连上操作定义；definition 为空表示 tool_operation 里没有它。"""

    binding_id: str
    operation: str
    function_name: str
    definition: ToolOperationTable | None


@dataclass(frozen=True, slots=True)
class CallTarget:
    """call_operation 一条查询取齐的东西。bound 为空：操作不在这个绑定里。"""

    binding: ToolBindingTable
    tool: InstalledToolTable
    bound: BoundOperation | None


@dataclass(frozen=True, slots=True)
class HttpCredentialRow:
    id: str
    agent_id: str
    kind: str
    header_name: str | None
    secret_enc: str
    allowed_origin: str


@dataclass(frozen=True, slots=True)
class EgressRuleRow:
    id: str
    scheme: str
    host: str
    port: int
    path_prefix: str


@dataclass(frozen=True, slots=True)
class FunctionVersionRow:
    """函数工具的一个版本里调用要用的列（tool_function_version，executor-v1.md 10.1）。"""

    id: str
    tool_id: str
    source: str
    config_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any] | None
    allowed_domains: tuple[str, ...]
    memory_mb: int


@dataclass(frozen=True, slots=True)
class PackageVersionRow:
    """已安装的包的一个版本里执行要用的列（tool_package_version）。"""

    id: str
    tool_id: str
    version: str
    sha256: str
    object_key: str
    manifest: Mapping[str, Any]  # 清单原文，省略的项没有补默认值
    permissions: Mapping[str, Any]  # 权限摘要（store-v1.md 3.6）：补过默认值，管理员确认的就是它


class ExecutionRepository(Protocol):
    """执行侧的取数和两种写（工具的 last_call_error、next_sync_at）。不提交，提交由调用方做。"""

    async def load_bindings(self, agent_id: str, binding_ids: Sequence[str]) -> list[BoundTool]:
        """绑定连工具；只取属于 agent_id 的。"""
        ...

    async def load_binding_operations(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> list[BoundOperation]:
        """绑定的全部操作连操作定义，能不能调用都取：能不能调用由执行侧按 2.7 判断。"""
        ...

    async def load_call_target(
        self, agent_id: str, binding_id: str, operation: str
    ) -> CallTarget | None:
        """一条查询取齐绑定、工具和操作；绑定不存在或不属于 agent_id 时为 None。

        技能整体绑定（没有 tool_binding_operation 行）：工具里有这个脚本，就算在绑定里。
        """
        ...

    async def load_egress_rules(
        self, scheme: str, hosts: Sequence[str], port: int
    ) -> list[EgressRuleRow]:
        """协议、端口相等，主机是 hosts 之一（精确主机和一级通配）的启用规则。"""
        ...

    async def load_http_credential(
        self, agent_id: str, credential_id: str
    ) -> HttpCredentialRow | None:
        """属于 agent_id 的 HTTP 凭据。"""
        ...

    async def load_function_version(
        self, tool_id: str, version_id: str
    ) -> FunctionVersionRow | None:
        """函数工具的一个版本；不存在或不属于 tool_id 时为 None。"""
        ...

    async def load_package_version(self, tool_id: str, version: str) -> PackageVersionRow | None:
        """已安装的包的一个版本，按版本号找，不看状态；没有时为 None。"""
        ...

    async def mark_call_error(self, tool_id: str, message: str, at: datetime) -> bool:
        """写 last_call_error、last_call_error_at；工具不存在时返回 False。"""
        ...

    async def mark_resync(self, tool_id: str, at: datetime, cooldown_seconds: int) -> bool:
        """把启用的工具的 next_sync_at 提前到 at；冷却期内刚同步过、或已经到期的不动。"""
        ...
