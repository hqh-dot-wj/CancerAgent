"""读审计，断言用。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import StoreAuditEventTable


async def audit_rows(
    db: async_sessionmaker[AsyncSession], action: str | None = None
) -> list[StoreAuditEventTable]:
    """按记下来的先后；action 为空时返回全部。"""
    stmt = select(StoreAuditEventTable).order_by(StoreAuditEventTable.id)
    if action is not None:
        stmt = stmt.where(StoreAuditEventTable.action == action)
    async with db() as session:
        return list(await session.scalars(stmt))


async def audit_brief(
    db: async_sessionmaker[AsyncSession], action: str
) -> list[tuple[str, str | None]]:
    """(结果, 错误码)。"""
    return [(row.outcome, row.error_code) for row in await audit_rows(db, action)]
