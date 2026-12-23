"""执行侧的查询，以及调用后对工具的两种写（docs/design/toolhub-v1.md 8.2–8.6、3.4、4.5，
store-v1.md 7.1，归 B2）。

- 读：describe_bindings、check_bindings 都是两条查询（绑定连工具；绑定的操作左连接操作定义，
  能不能调用都取）：能不能调用由执行侧用绑定接口的同一组函数判断（admin/binding_rules.py），
  不在 SQL 里另写一遍；call_operation 一条连接查询取齐绑定、工具和操作；HTTP 请求取候选的白名单
  规则和凭据。都按 agent_id 过滤，执行侧拿到以后再核对一遍。绑定、工具、操作给出 ORM 行。
  函数工具调用时另取当前版本（executor-v1.md 10.5）：按工具 id 和版本 id 一起查，只取调用要用的列，
  不取 analysis、发布说明这些。从仓库装的取 tool_package_version 的一行，按版本号找：被吊销以后状态
  不是 current，还是当前版本。
- 写：last_call_error（写库前已脱敏、截断）和 next_sync_at（排一次同步）。两种都不改 version，
  也不动 updated_at：它们不是配置变更，不该让后台的 ETag 失效。不提交，由调用方提交。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, Select, and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.toolhub.enums import ToolStatus, ToolType
from app.toolhub.execution.rows import (
    BoundOperation,
    BoundTool,
    CallTarget,
    EgressRuleRow,
    FunctionVersionRow,
    HttpCredentialRow,
    PackageVersionRow,
)
from app.toolhub.function_tables import ToolFunctionVersionTable
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.skills.names import RUN_SKILL_SCRIPT
from app.toolhub.tables import (
    EgressRuleTable,
    HttpCredentialTable,
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
    ToolOperationTable,
)

__all__ = ["ExecutionRepo"]

_ENABLED = ToolStatus.ENABLED.value


def _uuid(agent_id: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(agent_id)
    except ValueError:
        return None


def _bound(
    binding_id: str, operation: str, function_name: str, op: ToolOperationTable | None
) -> BoundOperation:
    return BoundOperation(
        binding_id=binding_id, operation=operation, function_name=function_name, definition=op
    )


type _OperationRows = Select[str, str, str, ToolOperationTable]


def _binding_operations(agent: uuid.UUID, binding_ids: Sequence[str]) -> _OperationRows:
    """绑定的操作连绑定；操作定义按 (tool_id, name) 左连接，由调用方决定内连还是加条件。"""
    link = ToolBindingOperationTable
    return (
        select(link.binding_id, link.operation, link.function_name, ToolOperationTable)
        .join(ToolBindingTable, ToolBindingTable.id == link.binding_id)
        .outerjoin(
            ToolOperationTable,
            and_(
                ToolOperationTable.tool_id == ToolBindingTable.tool_id,
                ToolOperationTable.name == link.operation,
            ),
        )
        .where(
            link.binding_id.in_(list(binding_ids)),
            link.agent_id == agent,
            ToolBindingTable.agent_id == agent,
        )
    )


class ExecutionRepo:
    """ExecutionRepository 的 SQL 实现（app/toolhub/execution/rows.py）。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def load_bindings(self, agent_id: str, binding_ids: Sequence[str]) -> list[BoundTool]:
        agent = _uuid(agent_id)
        if agent is None or not binding_ids:
            return []
        stmt = (
            select(ToolBindingTable, InstalledToolTable)
            .join(InstalledToolTable, InstalledToolTable.id == ToolBindingTable.tool_id)
            .where(
                ToolBindingTable.id.in_(list(binding_ids)),
                ToolBindingTable.agent_id == agent,
            )
        )
        rows = (await self._session.execute(stmt)).all()
        return [BoundTool(binding, tool) for binding, tool in rows]

    async def load_binding_operations(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> list[BoundOperation]:
        agent = _uuid(agent_id)
        if agent is None or not binding_ids:
            return []
        stmt = _binding_operations(agent, binding_ids).order_by(
            ToolBindingOperationTable.binding_id, ToolBindingOperationTable.operation
        )
        rows = (await self._session.execute(stmt)).all()
        return [_bound(binding_id, name, function, op) for binding_id, name, function, op in rows]

    async def load_call_target(
        self, agent_id: str, binding_id: str, operation: str
    ) -> CallTarget | None:
        agent = _uuid(agent_id)
        if agent is None:
            return None
        link = ToolBindingOperationTable
        stmt = (
            select(ToolBindingTable, InstalledToolTable, link.function_name, ToolOperationTable)
            .join(InstalledToolTable, InstalledToolTable.id == ToolBindingTable.tool_id)
            .outerjoin(
                link, and_(link.binding_id == ToolBindingTable.id, link.operation == operation)
            )
            .outerjoin(
                ToolOperationTable,
                and_(
                    ToolOperationTable.tool_id == ToolBindingTable.tool_id,
                    ToolOperationTable.name == operation,
                ),
            )
            .where(ToolBindingTable.id == binding_id, ToolBindingTable.agent_id == agent)
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        binding, tool, function_name, op = row
        if tool.type == ToolType.SKILL.value and op is not None:
            function_name = RUN_SKILL_SCRIPT  # 技能整体绑定，没有 tool_binding_operation 行
        bound = None if function_name is None else _bound(binding.id, operation, function_name, op)
        return CallTarget(binding=binding, tool=tool, bound=bound)

    async def load_egress_rules(
        self, scheme: str, hosts: Sequence[str], port: int
    ) -> list[EgressRuleRow]:
        if not hosts:
            return []
        stmt = (
            select(EgressRuleTable)
            .where(
                EgressRuleTable.enabled.is_(True),
                EgressRuleTable.scheme == scheme,
                EgressRuleTable.port == port,
                EgressRuleTable.host.in_(list(hosts)),
            )
            .order_by(EgressRuleTable.id)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            EgressRuleRow(
                id=row.id,
                scheme=row.scheme,
                host=row.host,
                port=row.port,
                path_prefix=row.path_prefix,
            )
            for row in rows
        ]

    async def load_http_credential(
        self, agent_id: str, credential_id: str
    ) -> HttpCredentialRow | None:
        agent = _uuid(agent_id)
        if agent is None:
            return None
        stmt = select(HttpCredentialTable).where(
            HttpCredentialTable.id == credential_id, HttpCredentialTable.agent_id == agent
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        return HttpCredentialRow(
            id=row.id,
            agent_id=str(row.agent_id),
            kind=row.kind,
            header_name=row.header_name,
            secret_enc=row.secret_enc,
            allowed_origin=row.allowed_origin,
        )

    async def load_function_version(
        self, tool_id: str, version_id: str
    ) -> FunctionVersionRow | None:
        version = ToolFunctionVersionTable
        stmt = select(
            version.id,
            version.tool_id,
            version.source,
            version.config_schema,
            version.output_schema,
            version.allowed_domains,
            version.memory_mb,
        ).where(version.id == version_id, version.tool_id == tool_id)
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        return FunctionVersionRow(
            id=row.id,
            tool_id=row.tool_id,
            source=row.source,
            config_schema=row.config_schema,
            output_schema=row.output_schema,
            allowed_domains=tuple(row.allowed_domains),
            memory_mb=row.memory_mb,
        )

    async def load_package_version(self, tool_id: str, version: str) -> PackageVersionRow | None:
        package = ToolPackageVersionTable
        stmt = select(
            package.id,
            package.tool_id,
            package.version,
            package.sha256,
            package.object_key,
            package.manifest,
            package.permissions,
        ).where(package.tool_id == tool_id, package.version == version)
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        return PackageVersionRow(
            id=row.id,
            tool_id=row.tool_id,
            version=row.version,
            sha256=row.sha256,
            object_key=row.object_key,
            manifest=row.manifest,
            permissions=row.permissions,
        )

    async def mark_call_error(self, tool_id: str, message: str, at: datetime) -> bool:
        stmt = (
            update(InstalledToolTable)
            .where(InstalledToolTable.id == tool_id)
            .values(
                last_call_error=message,
                last_call_error_at=at,
                updated_at=InstalledToolTable.updated_at,
            )
            .execution_options(synchronize_session=False)
        )
        result = cast(CursorResult[Any], await self._session.execute(stmt))
        return result.rowcount > 0

    async def mark_resync(self, tool_id: str, at: datetime, cooldown_seconds: int) -> bool:
        synced_before = at - timedelta(seconds=cooldown_seconds)
        stmt = (
            update(InstalledToolTable)
            .where(
                InstalledToolTable.id == tool_id,
                InstalledToolTable.status == _ENABLED,
                or_(
                    InstalledToolTable.next_sync_at.is_(None),
                    InstalledToolTable.next_sync_at > at,
                ),
                or_(
                    InstalledToolTable.last_synced_at.is_(None),
                    InstalledToolTable.last_synced_at <= synced_before,
                ),
            )
            .values(next_sync_at=at, updated_at=InstalledToolTable.updated_at)
            .execution_options(synchronize_session=False)
        )
        result = cast(CursorResult[Any], await self._session.execute(stmt))
        return result.rowcount > 0
