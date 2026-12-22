"""文档批量操作（knowledge-admin-v2.md 第 3.2 节）：启停、删除、加标签、移除标签、设有效期。

- 加锁顺序同单个文档的写：先共享锁知识库（挡住并发删库、换模型的切换），再按 id 顺序一次
  FOR UPDATE 锁住这批文档；
- 文档行的改动在内存里改完、一次 flush 写入；分块和向量的启停各一条 UPDATE；
- 单个文档不满足条件时记进 failed（不存在 DOCUMENT_NOT_FOUND，删除中 DOCUMENT_STATE_CONFLICT，
  加标签后超过上限 DOCUMENT_TAG_INVALID），不让整批失败；已是目标状态的算成功、不写库；
- 状态规则和单个文档的接口一致：只有删除中的文档不能启停、改标签和有效期；删除中的再删算成功；
- 审计只记一条 knowledge.document.batch，summary 为 {action, count, failed}；
- 提交之后刷新一次库级统计，删除的再投递清理任务（dispatch_each 并发投递）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils import utcnow
from app.iam.resource_deps import AuthorizedResource
from app.knowledge import task_names
from app.knowledge.bases_service import KnowledgeContext, kb_id_of, lock_kb, record_kb_event
from app.knowledge.counts import refresh_kb_counts_after_commit
from app.knowledge.dispatch import dispatch_each
from app.knowledge.enums import DocumentBatchAction, DocumentStatus
from app.knowledge.ports import TaskQueue
from app.knowledge.schemas.documents import DOCUMENT_TAGS_MAX, normalize_document_tags
from app.knowledge.schemas.documents_admin import (
    DocumentBatchFailureOut,
    DocumentBatchIn,
    DocumentBatchOut,
)
from app.knowledge.tables import DocumentTable

__all__ = ["batch_documents"]

NOT_FOUND = "DOCUMENT_NOT_FOUND"
STATE_CONFLICT = "DOCUMENT_STATE_CONFLICT"
TAG_INVALID = "DOCUMENT_TAG_INVALID"
_DELETING = DocumentStatus.DELETING.value
_TOGGLES = {DocumentBatchAction.ENABLE: True, DocumentBatchAction.DISABLE: False}

# 这批文档在线版本的分块，以及它们在各空间的向量；启用时被单独停用的段落仍保持停用
_DISABLE_CHUNKS_SQL = """
UPDATE kb_chunk AS c SET enabled = false
FROM kb_document AS d
WHERE d.id = ANY(CAST(:ids AS uuid[]))
  AND c.document_id = d.id AND c.doc_version = d.active_version AND c.enabled
"""

_ENABLE_CHUNKS_SQL = """
UPDATE kb_chunk AS c SET enabled = true
FROM kb_document AS d, kb_paragraph AS p
WHERE d.id = ANY(CAST(:ids AS uuid[]))
  AND c.document_id = d.id AND c.doc_version = d.active_version
  AND p.id = c.paragraph_id AND p.enabled AND NOT c.enabled
"""

_DISABLE_VECTORS_SQL = """
UPDATE kb_chunk_vector SET enabled = false
WHERE enabled AND chunk_id IN (
  SELECT c.id FROM kb_chunk AS c
  JOIN kb_document AS d ON d.id = c.document_id AND c.doc_version = d.active_version
  WHERE d.id = ANY(CAST(:ids AS uuid[]))
)
"""

_ENABLE_VECTORS_SQL = """
UPDATE kb_chunk_vector SET enabled = true
WHERE NOT enabled AND chunk_id IN (
  SELECT c.id FROM kb_chunk AS c
  JOIN kb_document AS d ON d.id = c.document_id AND c.doc_version = d.active_version
  JOIN kb_paragraph AS p ON p.id = c.paragraph_id
  WHERE d.id = ANY(CAST(:ids AS uuid[])) AND p.enabled
)
"""


@dataclass(slots=True)
class _Outcome:
    """succeeded 含已是目标状态、不用写的文档；changed 是真正改了的文档行。"""

    succeeded: list[DocumentTable] = field(default_factory=list)
    changed: list[DocumentTable] = field(default_factory=list)
    failed: list[DocumentBatchFailureOut] = field(default_factory=list)

    def fail(self, document_id: uuid.UUID, code: str) -> None:
        self.failed.append(DocumentBatchFailureOut(document_id=str(document_id), code=code))

    def done(self, row: DocumentTable, *, changed: bool) -> None:
        self.succeeded.append(row)
        if changed:
            self.changed.append(row)

    def ids(self) -> list[uuid.UUID]:
        return [row.id for row in self.changed]


async def _lock_documents(
    session: AsyncSession, kb_id: uuid.UUID, ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, DocumentTable]:
    stmt = (
        select(DocumentTable)
        .where(DocumentTable.kb_id == kb_id, DocumentTable.id.in_(ids))
        .order_by(DocumentTable.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    result = await session.execute(stmt)
    return {row.id: row for row in result.scalars()}


def _merged_tags(row: DocumentTable, action: DocumentBatchAction, tags: Sequence[str]) -> list[str]:
    current = list(row.tags or ())
    if action is DocumentBatchAction.ADD_TAGS:
        return list(dict.fromkeys([*current, *tags]))
    removed = set(tags)
    return [tag for tag in current if tag not in removed]


def _apply(
    row: DocumentTable, data: DocumentBatchIn, tags: Sequence[str], outcome: _Outcome
) -> None:
    """在内存里改一份文档；不写库。"""
    action = data.action
    if row.status == _DELETING:
        if action is DocumentBatchAction.DELETE:
            outcome.done(row, changed=False)
        else:
            outcome.fail(row.id, STATE_CONFLICT)
        return
    if action in _TOGGLES:
        changed = row.enabled != _TOGGLES[action]
        row.enabled = _TOGGLES[action]
    elif action is DocumentBatchAction.DELETE:
        changed = True
        row.status, row.lease_token, row.lease_until = _DELETING, None, None
    elif action is DocumentBatchAction.SET_EXPIRES:
        changed = row.expires_at != data.expires_at
        row.expires_at = data.expires_at
    else:
        merged = _merged_tags(row, action, tags)
        if len(merged) > DOCUMENT_TAGS_MAX:
            outcome.fail(row.id, TAG_INVALID)
            return
        changed = merged != list(row.tags or ())
        row.tags = merged
    outcome.done(row, changed=changed)


def _plan(
    rows: dict[uuid.UUID, DocumentTable], ids: Sequence[uuid.UUID], data: DocumentBatchIn
) -> _Outcome:
    tags = normalize_document_tags(data.tags or ())
    outcome = _Outcome()
    for document_id in ids:
        row = rows.get(document_id)
        if row is None:
            outcome.fail(document_id, NOT_FOUND)
        else:
            _apply(row, data, tags, outcome)
    return outcome


async def _write(session: AsyncSession, action: DocumentBatchAction, outcome: _Outcome) -> None:
    """文档行一次 flush；启停、删除再改在线版本的分块和向量（各一条 UPDATE）。"""
    now = utcnow()
    for row in outcome.changed:
        row.updated_at = now
    await session.flush()
    params = {"ids": outcome.ids()}
    if not params["ids"] or action not in {*_TOGGLES, DocumentBatchAction.DELETE}:
        return
    if action is DocumentBatchAction.ENABLE:
        await session.execute(text(_ENABLE_CHUNKS_SQL), params)
        await session.execute(text(_ENABLE_VECTORS_SQL), params)
        return
    await session.execute(text(_DISABLE_CHUNKS_SQL), params)
    await session.execute(text(_DISABLE_VECTORS_SQL), params)


async def batch_documents(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    data: DocumentBatchIn,
    *,
    queue: TaskQueue,
) -> DocumentBatchOut:
    """一次最多 BATCH_DOCUMENTS_MAX 份，重复的 id 只算一次；结果按 id 排序。"""
    kb_id = kb_id_of(resource)
    ids = sorted(set(data.document_ids))
    await lock_kb(ctx.session, kb_id, exclusive=False)
    rows = await _lock_documents(ctx.session, kb_id, ids)
    outcome = _plan(rows, ids, data)
    await _write(ctx.session, data.action, outcome)
    summary = {
        "action": data.action.value,
        "count": len(outcome.succeeded),
        "failed": len(outcome.failed),
    }
    await record_kb_event(ctx, "knowledge.document.batch", resource.ref, summary)
    await refresh_kb_counts_after_commit(ctx.session, kb_id)
    if data.action is DocumentBatchAction.DELETE:
        await dispatch_each(queue, task_names.PURGE_DOCUMENT, outcome.ids())
    return DocumentBatchOut(
        succeeded=[str(row.id) for row in outcome.succeeded], failed=outcome.failed
    )
