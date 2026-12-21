"""文档服务（docs/design/knowledge-v1.md 第 6.1、6.4、11.2 节）。

- 上传分两步：先建 uploading 状态的文档行、发预签名 POST 表单（大小上限就是声明的大小），
  浏览器直传对象存储；再调 complete，用 HEAD 核对对象在、大小对，转入 processing(parse)；
- 去重：同库未删除的文档里 sha256 唯一，部分唯一索引兜住并发的两次上传；
- 文档级变更（完成上传、重试、重建、启停、删除）只锁文档行，知识库只读一下状态（第 7 节）；
- 改状态时清掉租约：还拿着旧租约的 worker 凭令牌提交时影响 0 行，自己放弃。
- 改了文档数或已启用分块数的操作（新建上传、启停、删除），提交之后另起事务刷新知识库的统计列。
"""

from __future__ import annotations

import mimetypes
import uuid
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import (
    CursorPage,
    CursorPayload,
    capped_count,
    decode_cursor,
    encode_cursor,
)
from app.core.storage import raw_document_key, sanitize_filename
from app.core.utils import utcnow, uuid7
from app.iam.resource_deps import AuthorizedResource
from app.knowledge import task_names
from app.knowledge.bases_service import (
    STAGE_TASKS,
    KnowledgeContext,
    dispatch,
    ensure_kb_writable,
    invalid_cursor,
    kb_event,
    kb_id_of,
    lock_kb,
    name_filter,
    newest_first_page,
    record_kb_event,
    reject,
    restart_values,
    time_cursor,
)
from app.knowledge.counts import refresh_kb_counts_after_commit
from app.knowledge.enums import ChunkSourceType, DocumentStage, DocumentStatus
from app.knowledge.errors import (
    document_duplicate,
    document_not_found,
    document_state_conflict,
    file_too_large,
    unsupported_file_type,
    upload_incomplete,
)
from app.knowledge.file_types import UPLOAD_EXTENSIONS, extension_of
from app.knowledge.ports import ObjectStorage, TaskQueue
from app.knowledge.schemas.documents import (
    DocumentDetailOut,
    DocumentOut,
    DocumentUpdateIn,
    ParagraphOut,
    UploadCreatedOut,
    UploadCreateIn,
    UploadTicketOut,
    normalize_document_tags,
)
from app.knowledge.tables import ChunkTable, DocumentTable, ParagraphTable
from app.knowledge.vectors import set_document_vectors_enabled

DEFAULT_MIME_TYPE = "application/octet-stream"
# 上传链接过期后还能完成上传的宽限。必须小于巡检清过期上传的宽限（reconcile.UPLOAD_GRACE，1 小时）：
# 否则巡检刚删完对象、这里又把文档转进解析，解析会以「原文件不存在」失败。
UPLOAD_COMPLETE_GRACE = timedelta(minutes=30)
_UPLOADING = DocumentStatus.UPLOADING.value
_DELETING = DocumentStatus.DELETING.value


# ---------------------------------------------------------------- 取文档行


def _document_uuid(raw: str) -> uuid.UUID:
    """路径里的 id 不是合法 UUID 时按不存在处理。"""
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise document_not_found() from None


async def find_document(session: AsyncSession, kb_id: uuid.UUID, raw_id: str) -> DocumentTable:
    """只在这个知识库里找：别的库的文档 id 一律 404。"""
    stmt = select(DocumentTable).where(
        DocumentTable.id == _document_uuid(raw_id), DocumentTable.kb_id == kb_id
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise document_not_found()
    return row


async def lock_document(session: AsyncSession, kb_id: uuid.UUID, raw_id: str) -> DocumentTable:
    """先确认知识库没在删除，再排他锁住文档行。"""
    await ensure_kb_writable(session, kb_id)
    stmt = (
        select(DocumentTable)
        .where(DocumentTable.id == _document_uuid(raw_id), DocumentTable.kb_id == kb_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise document_not_found()
    return row


def _apply(row: DocumentTable, values: Mapping[str, Any]) -> None:
    for name, value in values.items():
        setattr(row, name, value)


# ---------------------------------------------------------------- 上传


async def _checked_upload(
    ctx: KnowledgeContext, resource: AuthorizedResource, data: UploadCreateIn
) -> str:
    """返回清洗后的文件名。扩展名不支持、文件过大都记一条失败审计再拒绝。"""
    summary = {"name": data.filename, "size_bytes": data.size_bytes}
    event = kb_event(ctx, "knowledge.document.upload", resource.ref, summary)
    try:
        filename = sanitize_filename(data.filename)
    except ValueError:
        raise await reject(ctx, unsupported_file_type(data.filename), event) from None
    if extension_of(filename) not in UPLOAD_EXTENSIONS:
        raise await reject(ctx, unsupported_file_type(filename), event)
    max_bytes = ctx.settings.knowledge_upload_max_bytes
    if data.size_bytes > max_bytes:
        raise await reject(ctx, file_too_large(max_bytes), event)
    return filename


async def _duplicate_of(session: AsyncSession, kb_id: uuid.UUID, sha256: str) -> uuid.UUID | None:
    stmt = select(DocumentTable.id).where(
        DocumentTable.kb_id == kb_id,
        DocumentTable.sha256 == sha256,
        DocumentTable.status != _DELETING,
    )
    return (await session.execute(stmt.limit(1))).scalar_one_or_none()


async def _insert_document(session: AsyncSession, row: DocumentTable) -> None:
    """在保存点里插入：并发的同一文件撞上部分唯一索引时，只回滚这一步，再报重复。"""
    try:
        async with session.begin_nested():
            session.add(row)
    except IntegrityError:
        existing = await _duplicate_of(session, row.kb_id, row.sha256)
        if existing is None:
            raise
        raise document_duplicate(str(existing)) from None


async def create_upload(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    data: UploadCreateIn,
    *,
    storage: ObjectStorage,
) -> UploadCreatedOut:
    """建 uploading 状态的文档行，返回直传表单。共享锁住知识库：库开始删除后不再进新文档。"""
    filename = await _checked_upload(ctx, resource, data)
    kb = await lock_kb(ctx.session, kb_id_of(resource), exclusive=False)
    existing = await _duplicate_of(ctx.session, kb.id, data.sha256)
    if existing is not None:
        raise document_duplicate(str(existing))
    document_id = uuid7()
    mime_type = data.mime_type or mimetypes.guess_type(filename)[0] or DEFAULT_MIME_TYPE
    row = DocumentTable(
        id=document_id,
        kb_id=kb.id,
        name=filename,
        mime_type=mime_type,
        size_bytes=data.size_bytes,
        sha256=data.sha256,
        storage_key=raw_document_key(str(kb.id), str(document_id), filename),
        status=_UPLOADING,
        stage=None,
        enabled=True,
        active_version=0,
        parse_report={},
        attempts=0,
        uploaded_by=ctx.principal.user_id,
    )
    await _insert_document(ctx.session, row)
    summary = {"document_id": str(document_id), "name": filename, "size_bytes": data.size_bytes}
    await record_kb_event(ctx, "knowledge.document.upload", resource.ref, summary)
    post = storage.presign_post(
        row.storage_key,
        max_bytes=data.size_bytes,
        content_type=mime_type,
        expires_in=ctx.settings.knowledge_upload_url_ttl_seconds,
    )
    ticket = UploadTicketOut(
        url=post.url,
        fields=post.fields,
        expires_at=utcnow() + timedelta(seconds=post.expires_in),
    )
    await refresh_kb_counts_after_commit(ctx.session, kb.id)
    return UploadCreatedOut(document=DocumentOut.from_row(row), upload=ticket)


async def _restart(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    row: DocumentTable,
    *,
    stage: DocumentStage,
    action: str,
    summary: Mapping[str, Any],
    queue: TaskQueue,
) -> DocumentOut:
    """文档从 stage 重新进入流水线：写库和审计 → 提交 → 投递这个阶段的任务。"""
    _apply(row, restart_values(stage))
    await ctx.session.flush()
    await record_kb_event(ctx, action, resource.ref, {"document_id": str(row.id), **summary})
    await ctx.session.commit()
    await dispatch(queue, STAGE_TASKS[stage], row.id)
    return DocumentOut.from_row(row)


async def complete_upload(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    document_id: str,
    *,
    storage: ObjectStorage,
    queue: TaskQueue,
) -> DocumentOut:
    """对象不存在或大小和声明的不一样：409 UPLOAD_INCOMPLETE，文档留在 uploading，可以重传。"""
    row = await lock_document(ctx.session, kb_id_of(resource), document_id)
    if row.status != _UPLOADING:
        raise document_state_conflict(f"文档当前为 {row.status}，不在上传中")
    ttl = timedelta(seconds=ctx.settings.knowledge_upload_url_ttl_seconds)
    if utcnow() - row.created_at > ttl + UPLOAD_COMPLETE_GRACE:
        raise document_state_conflict("上传已过期，请删除这个文档后重新上传")
    head = await storage.head_object(row.storage_key)
    if head is None or head.size_bytes != row.size_bytes:
        summary = {
            "document_id": str(row.id),
            "size_bytes": row.size_bytes,
            "uploaded_bytes": head.size_bytes if head is not None else None,
        }
        event = kb_event(ctx, "knowledge.document.complete", resource.ref, summary)
        raise await reject(ctx, upload_incomplete(), event)
    return await _restart(
        ctx,
        resource,
        row,
        stage=DocumentStage.PARSE,
        action="knowledge.document.complete",
        summary={},
        queue=queue,
    )


# ---------------------------------------------------------------- 查询


async def list_documents(
    session: AsyncSession,
    resource: AuthorizedResource,
    *,
    status: DocumentStatus | None,
    q: str | None,
    cursor: str | None,
    limit: int,
) -> CursorPage[DocumentOut]:
    table = DocumentTable
    conditions = [table.kb_id == kb_id_of(resource)]
    if status is not None:
        conditions.append(table.status == status.value)
    matched = name_filter(table.name, q)
    if matched is not None:
        conditions.append(matched)
    page = await newest_first_page(
        session, table, conditions, keys=(table.created_at, table.id), cursor=cursor, limit=limit
    )
    items = [DocumentOut.from_row(row) for row in page.rows]
    return page.to_page(items, lambda row: time_cursor(row.created_at, row.id))


async def get_document(
    session: AsyncSession, resource: AuthorizedResource, document_id: str
) -> DocumentDetailOut:
    """段落数、分块数只数正在提供检索的版本；还没有可用版本时都是 0。"""
    row = await find_document(session, kb_id_of(resource), document_id)
    paragraphs = (
        select(func.count())
        .select_from(ParagraphTable)
        .where(
            ParagraphTable.document_id == row.id, ParagraphTable.doc_version == row.active_version
        )
        .scalar_subquery()
    )
    chunks = (
        select(func.count())
        .select_from(ChunkTable)
        .where(ChunkTable.document_id == row.id, ChunkTable.doc_version == row.active_version)
        .scalar_subquery()
    )
    counts = (await session.execute(select(paragraphs, chunks))).one()
    return DocumentDetailOut(
        **DocumentOut.fields_of(row),
        parse_report=dict(row.parse_report or {}),
        paragraph_count=int(counts[0]),
        chunk_count=int(counts[1]),
    )


def _position_cursor(row: ParagraphTable) -> str:
    return encode_cursor(CursorPayload(sort_value=str(row.position), id=str(row.id)))


def _position_after(cursor: str) -> int:
    try:
        return int(decode_cursor(cursor).sort_value)
    except ValueError as exc:
        raise invalid_cursor() from exc


async def list_paragraphs(
    session: AsyncSession,
    resource: AuthorizedResource,
    document_id: str,
    *,
    cursor: str | None,
    limit: int,
) -> CursorPage[ParagraphOut]:
    """正在提供检索的版本的段落，按文档内顺序（position 在一个版本内唯一）。"""
    row = await find_document(session, kb_id_of(resource), document_id)
    table = ParagraphTable
    conditions = [table.document_id == row.id, table.doc_version == row.active_version]
    total, capped = await capped_count(session, select(table.id).where(*conditions))
    stmt = select(table).where(*conditions)
    if cursor is not None:
        stmt = stmt.where(table.position > _position_after(cursor))
    stmt = stmt.order_by(table.position).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars().all())
    page = rows[:limit]
    has_more = len(rows) > limit
    q_counts: dict[uuid.UUID, int] = {}
    if page:
        q_stmt = (
            select(ChunkTable.paragraph_id, func.count())
            .where(
                ChunkTable.paragraph_id.in_([item.id for item in page]),
                ChunkTable.source_type == ChunkSourceType.QUESTION.value,
            )
            .group_by(ChunkTable.paragraph_id)
        )
        q_rows = (await session.execute(q_stmt)).all()
        q_counts = {pid: int(cnt) for pid, cnt in q_rows}
    return CursorPage(
        items=[
            ParagraphOut.from_row(paragraph, question_count=q_counts.get(paragraph.id, 0))
            for paragraph in page
        ],
        next_cursor=_position_cursor(page[-1]) if has_more else None,
        has_more=has_more,
        total=total,
        total_capped=capped,
    )


# ---------------------------------------------------------------- 重试、重建、启停、删除


async def retry_document(
    ctx: KnowledgeContext, resource: AuthorizedResource, document_id: str, *, queue: TaskQueue
) -> DocumentOut:
    """只有 failed 可以重试：阶段不变，从失败的那个阶段重新投递。"""
    row = await lock_document(ctx.session, kb_id_of(resource), document_id)
    if row.status != DocumentStatus.FAILED.value:
        raise document_state_conflict(f"只有失败的文档可以重试，当前为 {row.status}")
    stage = DocumentStage(row.stage) if row.stage is not None else DocumentStage.PARSE
    return await _restart(
        ctx,
        resource,
        row,
        stage=stage,
        action="knowledge.document.retry",
        summary={"stage": stage.value},
        queue=queue,
    )


async def reindex_document(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    document_id: str,
    *,
    reparse: bool,
    queue: TaskQueue,
) -> DocumentOut:
    """只有 ready 可以重建；旧版本照常提供检索，直到新版本收尾。"""
    row = await lock_document(ctx.session, kb_id_of(resource), document_id)
    if row.status != DocumentStatus.READY.value:
        raise document_state_conflict(f"只有已就绪的文档可以重建，当前为 {row.status}")
    stage = DocumentStage.PARSE if reparse else DocumentStage.CHUNK
    return await _restart(
        ctx,
        resource,
        row,
        stage=stage,
        action="knowledge.document.reindex",
        summary={"reparse": reparse},
        queue=queue,
    )


async def set_document_enabled(
    ctx: KnowledgeContext, resource: AuthorizedResource, document_id: str, *, enabled: bool
) -> DocumentOut:
    """改用户意图 enabled，连同正在提供检索的版本的分块和各空间的向量一起改。

    正在构建的新版本不用管：收尾时按文档的 enabled 打开。已经是目标状态时不写库、不记审计。
    """
    row = await lock_document(ctx.session, kb_id_of(resource), document_id)
    if row.status == _DELETING:
        raise document_state_conflict("文档正在删除")
    if row.enabled == enabled:
        return DocumentOut.from_row(row)
    row.enabled = enabled
    if row.active_version > 0:
        await set_document_vectors_enabled(
            ctx.session, document_id=row.id, doc_version=row.active_version, enabled=enabled
        )
    await ctx.session.flush()
    action = "knowledge.document.enable" if enabled else "knowledge.document.disable"
    await record_kb_event(ctx, action, resource.ref, {"document_id": str(row.id)})
    await refresh_kb_counts_after_commit(ctx.session, row.kb_id)
    return DocumentOut.from_row(row)


async def update_document_meta(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    document_id: str,
    data: DocumentUpdateIn,
) -> DocumentOut:
    """更新文档的业务标签或过期时间；无需重建分块与向量，检索立即按新元数据过滤。"""
    tags = normalize_document_tags(data.tags) if data.tags is not None else None
    row = await lock_document(ctx.session, kb_id_of(resource), document_id)
    if row.status == _DELETING:
        raise document_state_conflict("文档正在删除")
    changed: list[str] = []
    if tags is not None and list(row.tags or ()) != tags:
        row.tags = tags
        changed.append("tags")
    if "expires_at" in data.model_fields_set and row.expires_at != data.expires_at:
        row.expires_at = data.expires_at
        changed.append("expires_at")
    if changed:
        row.updated_at = utcnow()
        await ctx.session.flush()
        summary = {"document_id": str(row.id), "fields": changed}
        await record_kb_event(ctx, "knowledge.document.update", resource.ref, summary)
    return DocumentOut.from_row(row)


async def delete_document(
    ctx: KnowledgeContext, resource: AuthorizedResource, document_id: str, *, queue: TaskQueue
) -> None:
    """标成 deleting 交给 purge_document；已在删除的重复请求什么都不做。

    同时关掉正在提供检索的版本：清理任务排队期间，检索也不会再返回这个文档。
    """
    row = await lock_document(ctx.session, kb_id_of(resource), document_id)
    if row.status == _DELETING:
        return
    if row.active_version > 0:
        await set_document_vectors_enabled(
            ctx.session, document_id=row.id, doc_version=row.active_version, enabled=False
        )
    _apply(row, {"status": _DELETING, "lease_token": None, "lease_until": None})
    await ctx.session.flush()
    summary = {"document_id": str(row.id), "name": row.name}
    await record_kb_event(ctx, "knowledge.document.delete", resource.ref, summary)
    await refresh_kb_counts_after_commit(ctx.session, row.kb_id)
    await dispatch(queue, task_names.PURGE_DOCUMENT, row.id)
