"""零命中与低分待优化问题回流池服务（docs/design/knowledge-v2.md 第 1.4、2.4 节）。

- record_missed_query 既供后台命中测试一键登记待优化问题，也供在线运行时自动上报零命中查询；
- 同库同规范化查询词（query_norm）处于 open 状态时自动原子累加 occurrences 与更新 last_seen_at。
"""

from __future__ import annotations

import uuid

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import CursorPage
from app.core.utils import utcnow, uuid7
from app.iam.resource_deps import AuthorizedResource
from app.knowledge.bases_service import (
    KnowledgeContext,
    ensure_kb_writable,
    kb_id_of,
    record_kb_event,
)
from app.knowledge.enums import MissedQueryStatus
from app.knowledge.errors import missed_query_not_found, query_empty
from app.knowledge.paging import newest_first_page, time_cursor
from app.knowledge.schemas.missed import MissedQueryOut, MissedQueryRecordIn
from app.knowledge.tables import MissedQueryTable
from app.knowledge.text import fold

__all__ = [
    "delete_missed_query",
    "list_missed_queries",
    "record_missed_query",
    "upsert_missed_query",
    "update_missed_query_status",
]


def _item_uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise missed_query_not_found() from None


async def upsert_missed_query(
    session: AsyncSession,
    *,
    kb_id: uuid.UUID,
    data: MissedQueryRecordIn,
) -> MissedQueryTable:
    """原子插入或累加 open 状态的待优化问题。调用方负责事务提交。"""
    cleaned = data.query.strip()
    norm = fold(cleaned)
    if not cleaned or not norm:
        raise query_empty()
    now = utcnow()
    table = MissedQueryTable
    stmt = (
        insert(table)
        .values(
            id=uuid7(),
            kb_id=kb_id,
            query_norm=norm,
            query_text=cleaned,
            source=data.source.value,
            status=MissedQueryStatus.OPEN.value,
            hit_count=data.hit_count,
            top_score=data.top_score,
            occurrences=1,
            last_seen_at=now,
        )
        .on_conflict_do_update(
            index_elements=["kb_id", "query_norm"],
            index_where=text("status = 'open'"),
            set_={
                "query_text": cleaned,
                "hit_count": data.hit_count,
                "top_score": data.top_score,
                "occurrences": table.occurrences + 1,
                "last_seen_at": now,
                "updated_at": now,
            },
        )
        .returning(table)
    )
    return (await session.execute(stmt)).scalar_one()


async def record_missed_query(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    data: MissedQueryRecordIn,
) -> MissedQueryOut:
    kb_id = kb_id_of(resource)
    await ensure_kb_writable(ctx.session, kb_id)
    row = await upsert_missed_query(ctx.session, kb_id=kb_id, data=data)
    summary = {"missed_id": str(row.id), "occurrences": row.occurrences, "source": row.source}
    await record_kb_event(ctx, "knowledge.missed_query.record", resource.ref, summary)
    return MissedQueryOut.from_row(row)


async def list_missed_queries(
    session: AsyncSession,
    resource: AuthorizedResource,
    *,
    status: MissedQueryStatus | None,
    cursor: str | None,
    limit: int,
) -> CursorPage[MissedQueryOut]:
    table = MissedQueryTable
    conditions = [table.kb_id == kb_id_of(resource)]
    if status is not None:
        conditions.append(table.status == status.value)
    page = await newest_first_page(
        session,
        table,
        conditions,
        keys=(table.last_seen_at, table.id),
        cursor=cursor,
        limit=limit,
    )
    items = [MissedQueryOut.from_row(row) for row in page.rows]
    return page.to_page(items, lambda row: time_cursor(row.last_seen_at, row.id))


async def update_missed_query_status(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    item_id: str,
    status: MissedQueryStatus,
) -> MissedQueryOut:
    kb_id = kb_id_of(resource)
    await ensure_kb_writable(ctx.session, kb_id)
    stmt = (
        select(MissedQueryTable)
        .where(MissedQueryTable.id == _item_uuid(item_id), MissedQueryTable.kb_id == kb_id)
        .with_for_update()
    )
    row = (await ctx.session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise missed_query_not_found()
    if row.status != status.value:
        row.status = status.value
        row.updated_at = utcnow()
        await ctx.session.flush()
        summary = {"missed_id": str(row.id), "status": status.value}
        await record_kb_event(ctx, "knowledge.missed_query.update", resource.ref, summary)
    return MissedQueryOut.from_row(row)


async def delete_missed_query(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    item_id: str,
) -> None:
    kb_id = kb_id_of(resource)
    await ensure_kb_writable(ctx.session, kb_id)
    stmt = (
        delete(MissedQueryTable)
        .where(MissedQueryTable.id == _item_uuid(item_id), MissedQueryTable.kb_id == kb_id)
        .returning(MissedQueryTable.id)
    )
    deleted = (await ctx.session.execute(stmt)).scalar_one_or_none()
    if deleted is None:
        raise missed_query_not_found()
    await record_kb_event(
        ctx, "knowledge.missed_query.delete", resource.ref, {"missed_id": str(deleted)}
    )
