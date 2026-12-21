"""术语服务（docs/design/knowledge-v1.md 第 2.7、3、6.4、11.3 节）。

术语存规范化后的值（text.normalize_term），同库唯一。增删术语时 term_version + 1，再投递
retokenize_knowledge_base 按批重算落后版本的分块词位；查询侧的前缀树缓存按版本号自然失效。
术语表变更是知识库级的：先排他锁住知识库行，版本号的加一不会丢。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import CursorPage
from app.core.utils import uuid7
from app.iam.resource_deps import AuthorizedResource
from app.knowledge import task_names
from app.knowledge.bases_service import (
    KnowledgeContext,
    dispatch,
    kb_id_of,
    kb_ref,
    lock_kb,
    newest_first_page,
    record_kb_event,
    time_cursor,
)
from app.knowledge.errors import term_invalid, term_not_found
from app.knowledge.ports import TaskQueue
from app.knowledge.schemas.terms import TermOut
from app.knowledge.tables import TermTable
from app.knowledge.text import normalize_term

AUDIT_TERMS_MAX = 50  # 审计里最多列出这么多个新增的术语，其余只计数


def normalized_terms(raw_terms: Sequence[str]) -> list[str]:
    """逐个规范化并去重（保持首次出现的顺序）；有一个不合法就整批拒绝，报出是哪一个。"""
    terms: dict[str, None] = {}
    for raw in raw_terms:
        try:
            terms[normalize_term(raw)] = None
        except ValueError as exc:
            raise term_invalid(f"「{raw}」：{exc}") from None
    return list(terms)


def _term_out(term_id: uuid.UUID, term: str, created_by: str, created_at: datetime) -> TermOut:
    return TermOut(id=str(term_id), term=term, created_by=created_by, created_at=created_at)


async def list_terms(
    session: AsyncSession, resource: AuthorizedResource, *, cursor: str | None, limit: int
) -> CursorPage[TermOut]:
    table = TermTable
    page = await newest_first_page(
        session,
        table,
        [table.kb_id == kb_id_of(resource)],
        keys=(table.created_at, table.id),
        cursor=cursor,
        limit=limit,
    )
    items = [_term_out(row.id, row.term, row.created_by, row.created_at) for row in page.rows]
    return page.to_page(items, lambda row: time_cursor(row.created_at, row.id))


async def add_terms(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    raw_terms: Sequence[str],
    *,
    queue: TaskQueue,
) -> list[TermOut]:
    """返回新增的项，已有的跳过；一个都没新增时不改版本号、不投递、不记审计。"""
    terms = normalized_terms(raw_terms)
    kb = await lock_kb(ctx.session, kb_id_of(resource), exclusive=True)
    values = [
        {"id": uuid7(), "kb_id": kb.id, "term": term, "created_by": ctx.principal.user_id}
        for term in terms
    ]
    stmt = (
        insert(TermTable)
        .values(values)
        .on_conflict_do_nothing(index_elements=["kb_id", "term"])
        .returning(TermTable.id, TermTable.term, TermTable.created_by, TermTable.created_at)
    )
    inserted = {row.term: row for row in (await ctx.session.execute(stmt)).all()}
    if not inserted:
        return []
    kb.term_version += 1
    await ctx.session.flush()
    added = [inserted[term] for term in terms if term in inserted]
    summary = {
        "count": len(added),
        "terms": [row.term for row in added[:AUDIT_TERMS_MAX]],
        "term_version": kb.term_version,
    }
    await record_kb_event(ctx, "knowledge.term.add", kb_ref(kb), summary)
    await ctx.session.commit()
    await dispatch(queue, task_names.RETOKENIZE_KNOWLEDGE_BASE, kb.id)
    return [_term_out(row.id, row.term, row.created_by, row.created_at) for row in added]


def _term_uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise term_not_found() from None


async def remove_term(
    ctx: KnowledgeContext, resource: AuthorizedResource, term_id: str, *, queue: TaskQueue
) -> None:
    target = _term_uuid(term_id)
    kb = await lock_kb(ctx.session, kb_id_of(resource), exclusive=True)
    stmt = (
        delete(TermTable)
        .where(TermTable.id == target, TermTable.kb_id == kb.id)
        .returning(TermTable.term)
    )
    term = (await ctx.session.execute(stmt)).scalar_one_or_none()
    if term is None:
        raise term_not_found()
    kb.term_version += 1
    await ctx.session.flush()
    summary = {"term_id": str(target), "term": term, "term_version": kb.term_version}
    await record_kb_event(ctx, "knowledge.term.remove", kb_ref(kb), summary)
    await ctx.session.commit()
    await dispatch(queue, task_names.RETOKENIZE_KNOWLEDGE_BASE, kb.id)
