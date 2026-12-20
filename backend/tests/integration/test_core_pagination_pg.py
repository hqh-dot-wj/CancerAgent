"""键集翻页条件在真实 PostgreSQL 上的回归测试：uuid 主键也要能翻页。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import AuditLogTable
from app.core.pagination import keyset_after

ROW_COUNT = 4
ACTION = "test.keyset"


@pytest.mark.integration
async def test_keyset_after_pages_uuid_primary_keys(pg_session: AsyncSession) -> None:
    """id 列是 uuid、游标里的 id 是字符串：按列类型绑定参数，两个方向都能翻页且不重不漏。"""
    base = datetime(2026, 12, 20, tzinfo=UTC)
    # 前两行时间相同，只能靠 id 区分先后
    times = [base, base, base + timedelta(seconds=1), base + timedelta(seconds=2)]
    rows = [AuditLogTable(id=uuid.uuid4(), action=ACTION, at=at) for at in times]
    pg_session.add_all(rows)
    await pg_session.flush()
    ordered = sorted(rows, key=lambda row: (row.at, row.id))

    async def page_after(row: AuditLogTable, *, descending: bool) -> list[uuid.UUID]:
        condition = keyset_after(
            AuditLogTable.at, AuditLogTable.id, row.at, str(row.id), descending=descending
        )
        stmt = select(AuditLogTable.id).where(AuditLogTable.action == ACTION, condition)
        stmt = stmt.order_by(AuditLogTable.at, AuditLogTable.id)
        return list((await pg_session.execute(stmt)).scalars())

    first, second = ordered[0], ordered[1]
    assert await page_after(first, descending=False) == [row.id for row in ordered[1:]]
    assert await page_after(second, descending=True) == [first.id]
    assert len(ordered) == ROW_COUNT
