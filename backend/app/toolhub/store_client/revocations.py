"""停用被吊销的版本（docs/design/store-v1.md 6.5）。

每次同步成功后都对照一遍，目录没变时也一样：上次吊销以后可能装过、切换过版本。按包和版本号匹配。

- 当前版本被吊销：工具和这个版本都改成 revoked。正在进行的调用跑完为止，之后的调用报 TOOL_REVOKED；
- 保留的旧版本被吊销：只改这个版本，以后切换不过去；
- 撤回不处理，只在页面上标出来。

状态、审计和 outbox 事件都在调用方的事务里，和写进目录的吊销一起提交。
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import SqlAuditSink
from app.core.outbox import enqueue_outbox_event
from app.toolhub.admin.context import touch
from app.toolhub.admin.tools_service import (
    TOOL_CHANGED_TOPIC,
    TOOL_RESOURCE,
    tool_changed_payload,
)
from app.toolhub.enums import PackageVersionStatus, StoreVersionStatus, ToolStatus
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.store_client.state import REVOKED_ACTION, system_event
from app.toolhub.store_tables import StorePackageVersionTable
from app.toolhub.tables import InstalledToolTable

__all__ = ["revoke_installed"]

_T = InstalledToolTable
_V = ToolPackageVersionTable
_S = StorePackageVersionTable


def _newly_revoked() -> ColumnElement[bool]:
    """吊销清单里有、装着的还没标成吊销的版本。"""
    return and_(
        _S.package_id == _V.package_id,
        _S.version == _V.version,
        _S.status == StoreVersionStatus.REVOKED.value,
        _V.status != PackageVersionStatus.REVOKED.value,
    )


async def _lock_tools(session: AsyncSession) -> dict[str, InstalledToolTable]:
    """先锁工具再读版本：升级、切换、卸载也先锁工具，锁住以后当前版本号不会再变。"""
    affected = select(_V.tool_id).join(_S, _newly_revoked())
    stmt = (
        select(_T)
        .where(_T.id.in_(affected))
        .order_by(_T.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    tools = (await session.execute(stmt)).scalars().all()
    return {tool.id: tool for tool in tools}


async def _revoke(
    session: AsyncSession,
    tool: InstalledToolTable,
    row: ToolPackageVersionTable,
    reason: str | None,
) -> None:
    current = row.version == tool.package_version
    row.status = PackageVersionStatus.REVOKED.value
    if current:
        tool.status = ToolStatus.REVOKED.value
        touch(tool)
        await enqueue_outbox_event(
            session, topic=TOOL_CHANGED_TOPIC, payload=tool_changed_payload(tool)
        )
    summary = {
        "package_id": row.package_id,
        "version": row.version,
        "reason": reason,
        "current": current,
    }
    event = system_event(
        REVOKED_ACTION,
        summary,
        resource_type=TOOL_RESOURCE,
        resource_id=tool.id,
        resource_name=tool.name,
    )
    await SqlAuditSink(session).record(event)


async def revoke_installed(session: AsyncSession) -> int:
    """返回新标成吊销的版本数。"""
    tools = await _lock_tools(session)
    if not tools:
        return 0
    stmt = (
        select(_V, _S.revoked_reason)
        .join(_S, _newly_revoked())
        .where(_V.tool_id.in_(tools))
        .order_by(_V.id)
        .execution_options(populate_existing=True)
    )
    rows = (await session.execute(stmt)).all()
    for row, reason in rows:
        await _revoke(session, tools[row.tool_id], row, reason)
    return len(rows)
