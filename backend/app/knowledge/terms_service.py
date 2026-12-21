"""术语服务（docs/design/knowledge-v1.md 第 2.7、3、6.4、11.3 节）。

术语存规范化后的值（text.normalize_term），同库唯一。增删术语时 term_version + 1，再投递
retokenize_knowledge_base 按批重算落后版本的分块词位；查询侧的前缀树缓存按版本号自然失效。
术语表变更是知识库级的：先排他锁住知识库行，版本号的加一不会丢。
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import delete, select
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
from app.knowledge.text.terms import MAX_SYNONYMS_PER_TERM

AUDIT_TERMS_MAX = 50  # 审计里最多列出这么多个新增的术语，其余只计数
_SYNONYM_SPLIT = re.compile(r"[,，、;；]+")


def _clean_word(raw: str) -> str:
    try:
        return normalize_term(raw)
    except ValueError as exc:
        raise term_invalid(f"「{raw}」：{exc}") from None


def normalize_synonyms(term: str, raw_synonyms: Sequence[str]) -> list[str]:
    """规范化同义词列表：去重、剔除主词自身，超上限或含非法项整批报 TERM_INVALID。"""
    cleaned: dict[str, None] = {}
    for raw in raw_synonyms:
        word = _clean_word(raw)
        if word != term:
            cleaned[word] = None
    if len(cleaned) > MAX_SYNONYMS_PER_TERM:
        raise term_invalid(f"单个术语最多设置 {MAX_SYNONYMS_PER_TERM} 个同义词")
    return list(cleaned)


def _parse_inline_entry(raw: str) -> tuple[str, list[str]]:
    """支持 '主词 = 同义词1, 同义词2' 行内简写；不含 '=' 时按普通单术语处理。"""
    if "=" not in raw:
        return _clean_word(raw), []
    head, tail = raw.split("=", 1)
    term = _clean_word(head)
    parts = [part for part in _SYNONYM_SPLIT.split(tail) if part.strip()]
    return term, normalize_synonyms(term, parts)


def normalized_term_entries(
    raw_terms: Sequence[str],
    extra_synonyms: Mapping[str, Sequence[str]] | None = None,
) -> list[tuple[str, list[str]]]:
    """规范化术语与同义词并按首次出现顺序合并同主词项。"""
    entries: dict[str, list[str]] = {}
    for raw in raw_terms:
        term, inline_syns = _parse_inline_entry(raw)
        bucket = entries.setdefault(term, [])
        for syn in inline_syns:
            if syn not in bucket:
                bucket.append(syn)
    for raw_key, raw_list in (extra_synonyms or {}).items():
        key = _clean_word(raw_key)
        if key in entries:
            merged = [*entries[key], *normalize_synonyms(key, raw_list)]
            entries[key] = normalize_synonyms(key, merged)
    for term, syns in entries.items():
        if len(syns) > MAX_SYNONYMS_PER_TERM:
            raise term_invalid(f"「{term}」：同义词不能超过 {MAX_SYNONYMS_PER_TERM} 个")
    return list(entries.items())


def normalized_terms(raw_terms: Sequence[str]) -> list[str]:
    """逐个规范化并去重（保持首次出现的顺序）；有一个不合法就整批拒绝，报出是哪一个。"""
    return [term for term, _ in normalized_term_entries(raw_terms)]


def _term_out(row: Any) -> TermOut:
    return TermOut(
        id=str(row.id),
        term=row.term,
        synonyms=list(row.synonyms or ()),
        created_by=row.created_by,
        created_at=row.created_at,
    )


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
    items = [_term_out(row) for row in page.rows]
    return page.to_page(items, lambda row: time_cursor(row.created_at, row.id))


async def add_terms(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    raw_terms: Sequence[str],
    *,
    extra_synonyms: Mapping[str, Sequence[str]] | None = None,
    queue: TaskQueue,
) -> list[TermOut]:
    """返回新增的项，已有的跳过；一个都没新增时不改版本号、不投递、不记审计。"""
    entries = normalized_term_entries(raw_terms, extra_synonyms)
    kb = await lock_kb(ctx.session, kb_id_of(resource), exclusive=True)
    values = [
        {
            "id": uuid7(),
            "kb_id": kb.id,
            "term": term,
            "synonyms": syns,
            "created_by": ctx.principal.user_id,
        }
        for term, syns in entries
    ]
    stmt = (
        insert(TermTable)
        .values(values)
        .on_conflict_do_nothing(index_elements=["kb_id", "term"])
        .returning(
            TermTable.id,
            TermTable.term,
            TermTable.synonyms,
            TermTable.created_by,
            TermTable.created_at,
        )
    )
    inserted = {row.term: row for row in (await ctx.session.execute(stmt)).all()}
    if not inserted:
        return []
    kb.term_version += 1
    await ctx.session.flush()
    added = [inserted[term] for term, _ in entries if term in inserted]
    summary = {
        "count": len(added),
        "terms": [row.term for row in added[:AUDIT_TERMS_MAX]],
        "term_version": kb.term_version,
    }
    await record_kb_event(ctx, "knowledge.term.add", kb_ref(kb), summary)
    await ctx.session.commit()
    await dispatch(queue, task_names.RETOKENIZE_KNOWLEDGE_BASE, kb.id)
    return [_term_out(row) for row in added]


def _term_uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise term_not_found() from None


async def update_term(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    term_id: str,
    raw_synonyms: Sequence[str],
    *,
    queue: TaskQueue,
) -> TermOut:
    """更新一条术语的同义词组；同义词集合实际变化时 term_version + 1 并投递重算词位。"""
    target = _term_uuid(term_id)
    kb = await lock_kb(ctx.session, kb_id_of(resource), exclusive=True)
    stmt = (
        select(TermTable).where(TermTable.id == target, TermTable.kb_id == kb.id).with_for_update()
    )
    row = (await ctx.session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise term_not_found()
    synonyms = normalize_synonyms(row.term, raw_synonyms)
    if list(row.synonyms or ()) == synonyms:
        return _term_out(row)
    row.synonyms = synonyms
    kb.term_version += 1
    await ctx.session.flush()
    summary = {
        "term_id": str(row.id),
        "term": row.term,
        "synonym_count": len(synonyms),
        "term_version": kb.term_version,
    }
    await record_kb_event(ctx, "knowledge.term.update", kb_ref(kb), summary)
    await ctx.session.commit()
    await dispatch(queue, task_names.RETOKENIZE_KNOWLEDGE_BASE, kb.id)
    return _term_out(row)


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
