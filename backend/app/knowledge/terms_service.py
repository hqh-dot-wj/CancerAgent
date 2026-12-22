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

from sqlalchemy import ColumnElement, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import CursorPage
from app.core.utils import uuid7
from app.iam.resource_deps import AuthorizedResource
from app.knowledge import task_names
from app.knowledge.bases_service import (
    KnowledgeContext,
    kb_id_of,
    kb_ref,
    lock_kb,
    record_kb_event,
)
from app.knowledge.dispatch import dispatch
from app.knowledge.errors import term_invalid, term_not_found
from app.knowledge.paging import LIKE_ESCAPE, contains_pattern, newest_first_page, time_cursor
from app.knowledge.ports import TaskQueue
from app.knowledge.schemas.terms import TermOut
from app.knowledge.tables import TermTable
from app.knowledge.text import normalize_term
from app.knowledge.text.normalize import fold
from app.knowledge.text.terms import MAX_SYNONYMS_PER_TERM

AUDIT_TERMS_MAX = 50  # 审计里最多列出这么多个新增的术语，其余只计数
_SYNONYM_SPLIT = re.compile(r"[,，、;；]+")
_FULLWIDTH_EQUALS = "＝"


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
    """支持 '主词 = 同义词1, 同义词2' 行内简写；不含 '=' 时按普通单术语处理。

    全角 '＝' 先折成半角：规范化（NFKC）在拆分之后，否则整行会被存成一个术语。
    """
    text = raw.replace(_FULLWIDTH_EQUALS, "=")
    if "=" not in text:
        return _clean_word(text), []
    head, tail = text.split("=", 1)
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


def _term_filter(q: str | None) -> ColumnElement[bool] | None:
    """按 fold 包含匹配主词或任一同义词：术语存的就是 fold 之后的值，直接 LIKE。"""
    query = fold(q or "")
    if not query:
        return None
    pattern = contains_pattern(query)
    words = func.unnest(TermTable.synonyms).table_valued("word").render_derived()
    synonym = select(1).select_from(words).where(words.c.word.like(pattern, escape=LIKE_ESCAPE))
    return or_(TermTable.term.like(pattern, escape=LIKE_ESCAPE), synonym.exists())


async def list_terms(
    session: AsyncSession,
    resource: AuthorizedResource,
    *,
    q: str | None = None,
    cursor: str | None,
    limit: int,
) -> CursorPage[TermOut]:
    table = TermTable
    conditions = [table.kb_id == kb_id_of(resource)]
    matched = _term_filter(q)
    if matched is not None:
        conditions.append(matched)
    page = await newest_first_page(
        session,
        table,
        conditions,
        keys=(table.created_at, table.id),
        cursor=cursor,
        limit=limit,
    )
    items = [_term_out(row) for row in page.rows]
    return page.to_page(items, lambda row: time_cursor(row.created_at, row.id))


async def _lock_existing_terms(
    session: AsyncSession, kb_id: uuid.UUID, terms: Sequence[str]
) -> dict[str, TermTable]:
    """本批里已存在的术语行，一次查出并加锁；知识库已排他锁住，不会有并发新增。"""
    stmt = (
        select(TermTable)
        .where(TermTable.kb_id == kb_id, TermTable.term.in_(list(terms)))
        .with_for_update()
    )
    rows = (await session.execute(stmt)).scalars().all()
    return {row.term: row for row in rows}


def _merge_into_existing(
    existing: Mapping[str, TermTable], entries: Sequence[tuple[str, list[str]]]
) -> list[TermTable]:
    """主词已存在时把请求里的同义词并进去：去重、不含主词，超过上限整批报 TERM_INVALID。

    返回同义词真正有变化的行（已改好 synonyms，等调用方 flush）。
    """
    changed: list[TermTable] = []
    for term, syns in entries:
        row = existing.get(term)
        if row is None or not syns:
            continue
        current = list(row.synonyms or ())
        merged = list(dict.fromkeys(word for word in (*current, *syns) if word != term))
        if len(merged) > MAX_SYNONYMS_PER_TERM:
            raise term_invalid(f"「{term}」：同义词不能超过 {MAX_SYNONYMS_PER_TERM} 个")
        if merged != current:
            row.synonyms = merged
            changed.append(row)
    return changed


async def _insert_new_terms(
    ctx: KnowledgeContext, kb_id: uuid.UUID, entries: Sequence[tuple[str, list[str]]]
) -> dict[str, Any]:
    if not entries:
        return {}
    values = [
        {
            "id": uuid7(),
            "kb_id": kb_id,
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
    return {row.term: row for row in (await ctx.session.execute(stmt)).all()}


async def add_terms(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    raw_terms: Sequence[str],
    *,
    extra_synonyms: Mapping[str, Sequence[str]] | None = None,
    queue: TaskQueue,
) -> list[TermOut]:
    """返回新增的项和同义词有变化的已有项；都没有时不改版本号、不投递、不记审计。"""
    entries = normalized_term_entries(raw_terms, extra_synonyms)
    kb = await lock_kb(ctx.session, kb_id_of(resource), exclusive=True)
    existing = await _lock_existing_terms(ctx.session, kb.id, [term for term, _ in entries])
    merged = _merge_into_existing(existing, entries)
    fresh = [(term, syns) for term, syns in entries if term not in existing]
    inserted = await _insert_new_terms(ctx, kb.id, fresh)
    if not inserted and not merged:
        return []
    kb.term_version += 1
    await ctx.session.flush()
    added = [inserted[term] for term, _ in entries if term in inserted]
    summary: dict[str, Any] = {
        "count": len(added),
        "terms": [row.term for row in added[:AUDIT_TERMS_MAX]],
        "term_version": kb.term_version,
    }
    if merged:
        summary["merged"] = [row.term for row in merged[:AUDIT_TERMS_MAX]]
    await record_kb_event(ctx, "knowledge.term.add", kb_ref(kb), summary)
    await ctx.session.commit()
    await dispatch(queue, task_names.RETOKENIZE_KNOWLEDGE_BASE, kb.id)
    changed = {row.term: row for row in (*added, *merged)}
    return [_term_out(changed[term]) for term, _ in entries if term in changed]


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
