"""段落在线精细治理服务（docs/design/knowledge-v2.md 第 2.2 节）。

支持对已就绪文档的单个段落做在线新增、改字纠偏、独立启停与删除。

手工修改的记录（knowledge-admin-v2.md 第 4 节），重建时据此继承（ingest/manual_edits.py）：
- 改源文件段落的正文或标题路径：origin 改成 edited，origin_sha 记改之前的 content_sha；
  再改不变（始终是源文件的哈希）；改手工新增的段落仍是 added；只改启停什么都不记；
- 补段：origin 为 added；
- 删源文件段落（parsed、edited）：把它的源文件哈希追加进文档的 removed_paragraph_shas；
  删手工新增的段落不记。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils import uuid7
from app.iam.resource_deps import AuthorizedResource
from app.knowledge.bases_service import KnowledgeContext, kb_id_of, record_kb_event
from app.knowledge.counts import refresh_kb_counts_after_commit
from app.knowledge.documents_service import find_document
from app.knowledge.enums import ChunkSourceType, DocumentStatus, ParagraphOrigin
from app.knowledge.errors import (
    document_state_conflict,
    last_paragraph_protected,
    paragraph_content_empty,
)
from app.knowledge.ingest.chunking import ParagraphDraft, build_chunks
from app.knowledge.paragraph_chunks import (
    ChunkBuildContext,
    KbWriteSpec,
    ParagraphTarget,
    SpaceEmbeddings,
    embed_texts_for_spaces,
    ensure_complete_embeddings,
    find_serving_paragraph,
    lock_ready_document_and_kb,
    next_doc_positions,
    prepare_chunk_rows,
    read_kb_spec,
    store_chunks_and_vectors,
)
from app.knowledge.ports import ModelHubPort
from app.knowledge.retrieval.models import knowledge_attribution
from app.knowledge.schemas.documents import ParagraphOut
from app.knowledge.schemas.paragraphs import ParagraphCreateIn, ParagraphUpdateIn
from app.knowledge.tables import ChunkTable, DocumentTable, ParagraphTable
from app.knowledge.text import embed_text, paragraph_sha
from app.knowledge.vectors import set_paragraph_vectors_enabled
from app.model_hub.catalog import estimate_text_tokens
from app.model_hub.domain import AttributionContext, UsagePurpose

__all__ = ["create_paragraph", "delete_paragraph", "get_paragraph", "update_paragraph"]

_READY = DocumentStatus.READY.value


@dataclass(frozen=True, slots=True)
class _RewritePlan:
    paragraph_id: str
    draft: ParagraphDraft
    enabled_override: bool | None
    items: Sequence[tuple[str, ChunkSourceType]]
    spec: KbWriteSpec
    embeddings: dict[int, SpaceEmbeddings]
    write_set: Sequence[int]


@dataclass(frozen=True, slots=True)
class _ParagraphSnapshot:
    document_id: uuid.UUID
    title_path: tuple[str, ...]
    content: str
    questions: tuple[str, ...]


def _embed_attribution(
    ctx: KnowledgeContext, kb_id: uuid.UUID, document_id: uuid.UUID
) -> AttributionContext:
    """在线改段、补段的向量化记在操作人名下（第 1.3 节）。"""
    return knowledge_attribution(
        ctx.principal.user_id,
        kb_id=kb_id,
        document_id=document_id,
        purpose=UsagePurpose.INGEST_EMBED,
    )


async def _count_questions(session: AsyncSession, paragraph_id: uuid.UUID) -> int:
    stmt = (
        select(func.count())
        .select_from(ChunkTable)
        .where(
            ChunkTable.paragraph_id == paragraph_id,
            ChunkTable.source_type == ChunkSourceType.QUESTION.value,
        )
    )
    return int((await session.execute(stmt)).scalar_one())


async def get_paragraph(
    session: AsyncSession, resource: AuthorizedResource, target: ParagraphTarget
) -> ParagraphOut:
    """读当前在线版本的单个段落（含关联问题数）。

    不在当前版本（文档重建后被替换、文档还没有就绪版本）时 404 PARAGRAPH_NOT_FOUND，
    文档不存在时 404 DOCUMENT_NOT_FOUND；不加锁，不要求文档已就绪。
    """
    doc = await find_document(session, kb_id_of(resource), target.document_id)
    para = await find_serving_paragraph(session, doc, target.paragraph_id)
    return ParagraphOut.from_row(para, question_count=await _count_questions(session, para.id))


async def _lock_with_embeddings(
    ctx: KnowledgeContext,
    kb_id: uuid.UUID,
    document_id: str,
    *,
    embed_inputs: Sequence[str],
    initial: dict[int, SpaceEmbeddings],
    model_hub: ModelHubPort,
) -> tuple[tuple[int, ...], DocumentTable, dict[int, SpaceEmbeddings]]:
    """加锁并确保写集合所有空间都有向量（并发发起换模型时补算一次再加锁）。"""
    write_set, doc = await lock_ready_document_and_kb(ctx.session, kb_id, document_id)
    if any(sid not in initial for sid in write_set):
        updated = await ensure_complete_embeddings(
            ctx.session,
            model_hub,
            texts=embed_inputs,
            attribution=_embed_attribution(ctx, kb_id, doc.id),
            existing=initial,
            write_set=write_set,
        )
        write_set, doc = await lock_ready_document_and_kb(ctx.session, kb_id, document_id)
        return write_set, doc, updated
    return write_set, doc, initial


async def create_paragraph(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    document_id: str,
    data: ParagraphCreateIn,
    *,
    model_hub: ModelHubPort,
) -> ParagraphOut:
    """在就绪文档末尾追加一个段落，切分并写齐全部写集合空间的向量。"""
    content = data.content.strip()
    if not content:
        raise paragraph_content_empty()
    kb_id = kb_id_of(resource)
    # 先确认文档在这个库里：路径上的 id 不对时不白调向量模型，计量也只记真实的文档
    target_doc = await find_document(ctx.session, kb_id, document_id)
    spec = await read_kb_spec(ctx.session, kb_id)
    draft = ParagraphDraft(title_path=tuple(data.title_path), content=content)
    body_texts = build_chunks(draft, spec.policy)
    embed_inputs = [embed_text(draft.title_path, piece) for piece in body_texts]
    initial = await embed_texts_for_spaces(
        ctx.session,
        model_hub,
        space_ids=spec.write_set,
        texts=embed_inputs,
        attribution=_embed_attribution(ctx, kb_id, target_doc.id),
    )
    write_set, doc, embeddings = await _lock_with_embeddings(
        ctx, kb_id, document_id, embed_inputs=embed_inputs, initial=initial, model_hub=model_hub
    )
    paragraph = await _insert_paragraph_and_chunks(
        ctx.session,
        doc=doc,
        draft=draft,
        body_texts=body_texts,
        spec=spec,
        embeddings=embeddings,
        write_set=write_set,
    )
    summary = {"document_id": str(doc.id), "paragraph_id": str(paragraph.id)}
    await record_kb_event(ctx, "knowledge.paragraph.create", resource.ref, summary)
    await refresh_kb_counts_after_commit(ctx.session, kb_id)
    return ParagraphOut.from_row(paragraph, question_count=0)


async def _insert_paragraph_and_chunks(
    session: AsyncSession,
    *,
    doc: DocumentTable,
    draft: ParagraphDraft,
    body_texts: Sequence[str],
    spec: KbWriteSpec,
    embeddings: dict[int, SpaceEmbeddings],
    write_set: Sequence[int],
) -> ParagraphTable:
    next_para_pos, next_chunk_pos = await next_doc_positions(session, doc.id, doc.active_version)
    paragraph = ParagraphTable(
        id=uuid7(),
        kb_id=spec.kb_id,
        document_id=doc.id,
        doc_version=doc.active_version,
        position=next_para_pos,
        title_path=list(draft.title_path),
        content=draft.content,
        content_sha=paragraph_sha(draft.content),
        token_count=estimate_text_tokens(draft.content),
        enabled=True,
        origin=ParagraphOrigin.ADDED.value,
    )
    session.add(paragraph)
    await session.flush()
    build_ctx = ChunkBuildContext(
        kb_id=spec.kb_id,
        document_id=doc.id,
        paragraph_id=paragraph.id,
        doc_version=doc.active_version,
        start_position=next_chunk_pos,
        enabled=doc.enabled,
    )
    prepared = prepare_chunk_rows(
        build_ctx,
        title_path=draft.title_path,
        items=[(piece, ChunkSourceType.BODY) for piece in body_texts],
        spec=spec,
    )
    await store_chunks_and_vectors(
        session, kb_id=spec.kb_id, prepared=prepared, embeddings=embeddings, write_set=write_set
    )
    return paragraph


async def update_paragraph(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    target: ParagraphTarget,
    data: ParagraphUpdateIn,
    *,
    model_hub: ModelHubPort,
) -> ParagraphOut:
    """在线修改段落正文/标题路径或切换启停；只改 enabled 时不重调向量网关。"""
    text_changed = "content" in data.model_fields_set or "title_path" in data.model_fields_set
    if not text_changed:
        return await _toggle_paragraph_only(ctx, resource, target, enabled=bool(data.enabled))
    return await _rewrite_paragraph(ctx, resource, target, data, model_hub=model_hub)


async def _toggle_paragraph_only(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    target: ParagraphTarget,
    *,
    enabled: bool,
) -> ParagraphOut:
    kb_id = kb_id_of(resource)
    _, doc = await lock_ready_document_and_kb(ctx.session, kb_id, target.document_id)
    para = await find_serving_paragraph(ctx.session, doc, target.paragraph_id)
    q_count = await _count_questions(ctx.session, para.id)
    if para.enabled == enabled:
        return ParagraphOut.from_row(para, question_count=q_count)
    para.enabled = enabled
    effective = doc.enabled and enabled
    await set_paragraph_vectors_enabled(ctx.session, paragraph_id=para.id, enabled=effective)
    await ctx.session.flush()
    action = "knowledge.paragraph.enable" if enabled else "knowledge.paragraph.disable"
    summary = {"document_id": str(doc.id), "paragraph_id": str(para.id)}
    await record_kb_event(ctx, action, resource.ref, summary)
    await refresh_kb_counts_after_commit(ctx.session, kb_id)
    return ParagraphOut.from_row(para, question_count=q_count)


async def _rewrite_paragraph(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    target: ParagraphTarget,
    data: ParagraphUpdateIn,
    *,
    model_hub: ModelHubPort,
) -> ParagraphOut:
    kb_id = kb_id_of(resource)
    spec = await read_kb_spec(ctx.session, kb_id)
    snapshot = await _read_snapshot(ctx.session, kb_id, target)
    new_content = data.content.strip() if data.content is not None else snapshot.content
    if not new_content:
        raise paragraph_content_empty()
    new_titles = tuple(data.title_path) if data.title_path is not None else snapshot.title_path
    draft = ParagraphDraft(title_path=new_titles, content=new_content)
    items: list[tuple[str, ChunkSourceType]] = [
        *((piece, ChunkSourceType.BODY) for piece in build_chunks(draft, spec.policy)),
        *((question, ChunkSourceType.QUESTION) for question in snapshot.questions),
    ]
    embed_inputs = [embed_text(new_titles, piece) for piece, _ in items]
    initial = await embed_texts_for_spaces(
        ctx.session,
        model_hub,
        space_ids=spec.write_set,
        texts=embed_inputs,
        attribution=_embed_attribution(ctx, kb_id, snapshot.document_id),
    )
    write_set, doc, embeddings = await _lock_with_embeddings(
        ctx,
        kb_id,
        target.document_id,
        embed_inputs=embed_inputs,
        initial=initial,
        model_hub=model_hub,
    )
    plan = _RewritePlan(
        paragraph_id=target.paragraph_id,
        draft=draft,
        enabled_override=data.enabled,
        items=items,
        spec=spec,
        embeddings=embeddings,
        write_set=write_set,
    )
    para = await _apply_paragraph_rewrite(ctx.session, doc, plan)
    summary = {"document_id": str(doc.id), "paragraph_id": str(para.id), "chunks": len(items)}
    await record_kb_event(ctx, "knowledge.paragraph.update", resource.ref, summary)
    await refresh_kb_counts_after_commit(ctx.session, kb_id)
    return ParagraphOut.from_row(para, question_count=len(snapshot.questions))


async def _apply_paragraph_rewrite(
    session: AsyncSession, doc: DocumentTable, plan: _RewritePlan
) -> ParagraphTable:
    para = await find_serving_paragraph(session, doc, plan.paragraph_id)
    _mark_edited(para, plan.draft)
    para.title_path = list(plan.draft.title_path)
    para.content = plan.draft.content
    para.content_sha = paragraph_sha(plan.draft.content)
    para.token_count = estimate_text_tokens(plan.draft.content)
    if plan.enabled_override is not None:
        para.enabled = plan.enabled_override
    _, next_chunk_pos = await next_doc_positions(session, doc.id, doc.active_version)
    await session.execute(delete(ChunkTable).where(ChunkTable.paragraph_id == para.id))
    build_ctx = ChunkBuildContext(
        kb_id=plan.spec.kb_id,
        document_id=doc.id,
        paragraph_id=para.id,
        doc_version=doc.active_version,
        start_position=next_chunk_pos,
        enabled=doc.enabled and para.enabled,
    )
    prepared = prepare_chunk_rows(
        build_ctx, title_path=plan.draft.title_path, items=plan.items, spec=plan.spec
    )
    await store_chunks_and_vectors(
        session,
        kb_id=plan.spec.kb_id,
        prepared=prepared,
        embeddings=plan.embeddings,
        write_set=plan.write_set,
    )
    return para


def _mark_edited(para: ParagraphTable, draft: ParagraphDraft) -> None:
    """源文件段落第一次被改了正文或标题路径：记成 edited，留下改之前的哈希。"""
    changed = para.content != draft.content or list(para.title_path or ()) != list(draft.title_path)
    if changed and para.origin == ParagraphOrigin.PARSED.value:
        para.origin = ParagraphOrigin.EDITED.value
        para.origin_sha = para.content_sha


async def _read_snapshot(
    session: AsyncSession, kb_id: uuid.UUID, target: ParagraphTarget
) -> _ParagraphSnapshot:
    doc = await find_document(session, kb_id, target.document_id)
    if doc.status != _READY or doc.active_version <= 0:
        raise document_state_conflict("只有已就绪的文档支持在线编辑段落")
    para = await find_serving_paragraph(session, doc, target.paragraph_id)
    q_stmt = (
        select(ChunkTable.content)
        .where(
            ChunkTable.paragraph_id == para.id,
            ChunkTable.source_type == ChunkSourceType.QUESTION.value,
        )
        .order_by(ChunkTable.position)
    )
    questions = tuple((await session.execute(q_stmt)).scalars().all())
    return _ParagraphSnapshot(doc.id, tuple(para.title_path or ()), para.content, questions)


async def delete_paragraph(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    target: ParagraphTarget,
) -> None:
    """删除单个段落（分块与向量级联删除）；文档只剩最后一个段落时拒绝删除。"""
    kb_id = kb_id_of(resource)
    _, doc = await lock_ready_document_and_kb(ctx.session, kb_id, target.document_id)
    para = await find_serving_paragraph(ctx.session, doc, target.paragraph_id)
    total_stmt = (
        select(func.count())
        .select_from(ParagraphTable)
        .where(
            ParagraphTable.document_id == doc.id,
            ParagraphTable.doc_version == doc.active_version,
        )
    )
    if int((await ctx.session.execute(total_stmt)).scalar_one()) <= 1:
        raise last_paragraph_protected()
    if para.origin != ParagraphOrigin.ADDED.value:
        removed = para.origin_sha or para.content_sha
        doc.removed_paragraph_shas = [*(doc.removed_paragraph_shas or ()), removed]
    await ctx.session.execute(delete(ParagraphTable).where(ParagraphTable.id == para.id))
    summary = {"document_id": str(doc.id), "paragraph_id": str(para.id)}
    await record_kb_event(ctx, "knowledge.paragraph.delete", resource.ref, summary)
    await refresh_kb_counts_after_commit(ctx.session, kb_id)
