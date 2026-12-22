"""评测集的增删改查，评测作业的提交与查询（docs/design/knowledge-v1.md 第 8.5、11.4、12 节）。

接口先过资源守卫：列表、详情要求 view，增删改和提交评测要求 edit。
用例收段落 id，同时存下这些段落的 content_sha：评测按 sha 匹配，重建后段落 id 变了用例也有效。
用例的出参带期望段落的文档名、标题路径和摘要（knowledge-admin-v2.md 第 3.6 节），一页一次查询。
成功的写操作和审计在同一个事务里（AuditSink.record）；summary 里不放问题原文。

评测不在请求里执行：提交时插入 queued 作业行、记审计、提交事务，然后投递 run_eval_job，
由 worker 执行（app.knowledge.eval_runs）。投递失败不报错，巡检会补投。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditSink
from app.core.errors import AppError
from app.core.pagination import (
    CursorPage,
    CursorPayload,
    capped_count,
    decode_cursor,
    encode_cursor,
)
from app.iam.errors import bad_request
from app.iam.principal import Principal
from app.iam.resources import ResourceRef
from app.knowledge import task_names
from app.knowledge.bases_service import lock_kb
from app.knowledge.dispatch import dispatch
from app.knowledge.errors import (
    eval_case_not_found,
    eval_cases_empty,
    eval_cases_limit,
    eval_paragraph_invalid,
    eval_run_active,
    eval_run_not_found,
)
from app.knowledge.paging import newest_first_page, time_cursor
from app.knowledge.ports import TaskQueue
from app.knowledge.retrieval.evaluation import (
    ParagraphBrief,
    live_paragraph_briefs,
    serving_paragraph_shas,
)
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.schemas.eval import (
    ACTIVE_EVAL_RUN_STATUSES,
    FINISHED_EVAL_RUN_STATUSES,
    EvalCaseIn,
    EvalCaseOut,
    EvalRunBriefOut,
    EvalRunOut,
    EvalRunStatus,
    ExpectedParagraphOut,
)
from app.knowledge.tables import EvalCaseTable, EvalRunTable

__all__ = [
    "EVAL_RUN_KEEP",
    "MAX_EVAL_CASES",
    "EvalContext",
    "case_outs",
    "create_eval_case",
    "delete_eval_case",
    "get_eval_run",
    "list_eval_cases",
    "list_eval_runs",
    "submit_eval_run",
    "update_eval_case",
]

AUDIT_CATEGORY = "knowledge"
ACTION_CREATE = "knowledge.eval_case.create"
ACTION_UPDATE = "knowledge.eval_case.update"
ACTION_DELETE = "knowledge.eval_case.delete"
ACTION_RUN = "knowledge.eval.run"
# 每库最多 100 条用例：worker 逐条检索，用例数决定一次作业要跑多久
MAX_EVAL_CASES = 100
# 每个库只留最近这么多条已结束的作业，提交新评测时删掉更早的
EVAL_RUN_KEEP = 20

_RUN = EvalRunTable
_ACTIVE_RUN = [status.value for status in ACTIVE_EVAL_RUN_STATUSES]
_FINISHED_RUN = [status.value for status in FINISHED_EVAL_RUN_STATUSES]


@dataclass(frozen=True, slots=True)
class EvalContext:
    """一次写请求：操作人、请求事务的会话与审计、通过 edit 守卫的知识库。"""

    session: AsyncSession
    audit: AuditSink
    principal: Principal
    kb: ResourceRef

    @property
    def kb_id(self) -> uuid.UUID:
        return uuid.UUID(self.kb.resource_id)


def _invalid_cursor() -> AppError:
    return bad_request("INVALID_CURSOR", "分页游标无效", "无法解析请求传入的分页 cursor 参数")


def _parse_cursor(token: str) -> tuple[datetime, uuid.UUID]:
    payload = decode_cursor(token)
    try:
        return datetime.fromisoformat(payload.sort_value), uuid.UUID(payload.id)
    except ValueError as exc:
        raise _invalid_cursor() from exc


def _cursor_of(row: EvalCaseTable) -> str:
    return encode_cursor(CursorPayload(sort_value=row.created_at.isoformat(), id=str(row.id)))


def _case_uuid(raw: str) -> uuid.UUID:
    """路径里的 id 不是合法 UUID 时按不存在处理。"""
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise eval_case_not_found() from exc


def _expected_out(brief: ParagraphBrief) -> ExpectedParagraphOut:
    return ExpectedParagraphOut(
        id=str(brief.paragraph_id),
        document_id=str(brief.document_id),
        document_name=brief.document_name,
        title_path=list(brief.title_path),
        snippet=brief.snippet,
    )


def _out(row: EvalCaseTable, briefs: Mapping[str, ParagraphBrief]) -> EvalCaseOut:
    """失效的期望段落：它的 sha 在这个库在服务的段落里找不到了（正文改了或文档删了）。

    expected_paragraphs 是还在服务的那些，按用例里的顺序、按 sha 去重；id 是现在在服务的段落
    （重建后和 expected_paragraph_ids 里存的可能不同）。
    """
    pairs = list(zip(row.expected_paragraph_ids, row.expected_paragraph_shas, strict=True))
    live = {sha: briefs[sha] for _, sha in pairs if sha in briefs}
    return EvalCaseOut(
        id=str(row.id),
        question=row.question,
        expected_paragraph_ids=[str(pid) for pid, _ in pairs],
        stale_paragraph_ids=[str(pid) for pid, sha in pairs if sha not in briefs],
        expected_paragraphs=[_expected_out(brief) for brief in live.values()],
        created_by=row.created_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def case_outs(
    session: AsyncSession, kb_id: uuid.UUID, rows: Sequence[EvalCaseTable]
) -> list[EvalCaseOut]:
    """一批用例的出参：全部期望段落一次查出还在的那些和展示信息。"""
    shas = {sha for row in rows for sha in row.expected_paragraph_shas}
    ids = {pid for row in rows for pid in row.expected_paragraph_ids}
    briefs = await live_paragraph_briefs(session, kb_id, shas, ids)
    return [_out(row, briefs) for row in rows]


async def _case_out(session: AsyncSession, row: EvalCaseTable) -> EvalCaseOut:
    (out,) = await case_outs(session, row.kb_id, [row])
    return out


def _event(ctx: EvalContext, action: str, summary: Mapping[str, Any]) -> AuditEvent:
    principal = ctx.principal
    return AuditEvent(
        action=action,
        category=AUDIT_CATEGORY,
        resource_type=ctx.kb.resource_type.value,
        resource_id=ctx.kb.resource_id,
        resource_name=ctx.kb.name,
        summary=dict(summary),
        actor=AuditActor(
            actor_id=principal.user_id,
            actor_type=ActorType.USER,
            actor_name=principal.display_name,
            ip=principal.client_ip,
            user_agent=principal.user_agent,
        ),
    )


def _case_summary(row: EvalCaseTable) -> dict[str, Any]:
    return {"case_id": str(row.id), "expected_count": len(row.expected_paragraph_ids)}


async def list_eval_cases(
    session: AsyncSession, kb_id: uuid.UUID, *, cursor: str | None, limit: int
) -> CursorPage[EvalCaseOut]:
    """按创建时间倒序翻页；每页一次查出全部期望段落里还在的那些和展示信息，标出失效的。"""
    case = EvalCaseTable
    total, capped = await capped_count(session, select(case.id).where(case.kb_id == kb_id))
    stmt = select(case).where(case.kb_id == kb_id)
    if cursor:
        created_at, case_id = _parse_cursor(cursor)
        stmt = stmt.where(tuple_(case.created_at, case.id) < tuple_(created_at, case_id))
    stmt = stmt.order_by(case.created_at.desc(), case.id.desc()).limit(limit + 1)
    result = await session.execute(stmt)
    rows = list(result.scalars().all())
    page = rows[:limit]
    has_more = len(rows) > limit
    return CursorPage[EvalCaseOut](
        items=await case_outs(session, kb_id, page),
        next_cursor=_cursor_of(page[-1]) if has_more else None,
        has_more=has_more,
        total=total,
        total_capped=capped,
    )


async def _count_cases(session: AsyncSession, kb_id: uuid.UUID) -> int:
    stmt = select(func.count()).select_from(EvalCaseTable).where(EvalCaseTable.kb_id == kb_id)
    return int((await session.execute(stmt)).scalar_one())


async def _find_case(session: AsyncSession, kb_id: uuid.UUID, raw_id: str) -> EvalCaseTable:
    """只认这个库自己的用例：别的库的用例 id 一律按不存在处理。"""
    stmt = select(EvalCaseTable).where(
        EvalCaseTable.id == _case_uuid(raw_id), EvalCaseTable.kb_id == kb_id
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise eval_case_not_found()
    return row


async def _expected_shas(
    ctx: EvalContext, paragraph_ids: Sequence[uuid.UUID], known: Mapping[uuid.UUID, str]
) -> list[str]:
    """和 paragraph_ids 一一对应的 content_sha。

    known 是用例里原有的段落：改用例时它们沿用存下的 sha，不要求还在服务，
    否则段落重建后（id 变了、正文没变）连改一下问题都会被拒。新加的段落必须属于这个库且在服务。
    """
    added = [pid for pid in paragraph_ids if pid not in known]
    resolved = await serving_paragraph_shas(ctx.session, ctx.kb_id, added)
    invalid = [pid for pid in added if pid not in resolved]
    if invalid:
        raise eval_paragraph_invalid(len(invalid))
    lookup = {**known, **resolved}
    return [lookup[pid] for pid in paragraph_ids]


async def create_eval_case(ctx: EvalContext, data: EvalCaseIn) -> EvalCaseOut:
    """上限按提交前的计数检查，不锁知识库行：并发新增偶尔多出一两条无妨。"""
    if await _count_cases(ctx.session, ctx.kb_id) >= MAX_EVAL_CASES:
        raise eval_cases_limit(MAX_EVAL_CASES)
    ids = list(data.expected_paragraph_ids)
    row = EvalCaseTable(
        kb_id=ctx.kb_id,
        question=data.question,
        expected_paragraph_ids=ids,
        expected_paragraph_shas=await _expected_shas(ctx, ids, {}),
        created_by=ctx.principal.user_id,
    )
    ctx.session.add(row)
    await ctx.session.flush()
    await ctx.audit.record(_event(ctx, ACTION_CREATE, _case_summary(row)))
    return await _case_out(ctx.session, row)


async def update_eval_case(ctx: EvalContext, case_id: str, data: EvalCaseIn) -> EvalCaseOut:
    row = await _find_case(ctx.session, ctx.kb_id, case_id)
    known = dict(zip(row.expected_paragraph_ids, row.expected_paragraph_shas, strict=True))
    ids = list(data.expected_paragraph_ids)
    shas = await _expected_shas(ctx, ids, known)
    row.question = data.question
    row.expected_paragraph_ids = ids
    row.expected_paragraph_shas = shas
    await ctx.session.flush()
    await ctx.audit.record(_event(ctx, ACTION_UPDATE, _case_summary(row)))
    return await _case_out(ctx.session, row)


async def delete_eval_case(ctx: EvalContext, case_id: str) -> None:
    stmt = (
        delete(EvalCaseTable)
        .where(EvalCaseTable.id == _case_uuid(case_id), EvalCaseTable.kb_id == ctx.kb_id)
        .returning(EvalCaseTable.id)
    )
    deleted = (await ctx.session.execute(stmt)).scalar_one_or_none()
    if deleted is None:
        raise eval_case_not_found()
    await ctx.audit.record(_event(ctx, ACTION_DELETE, {"case_id": str(deleted)}))


# ---------------------------------------------------------------- 评测作业


def _run_uuid(raw: str) -> uuid.UUID:
    """路径里的 id 不是合法 UUID 时按不存在处理。"""
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise eval_run_not_found() from exc


def _stored_options(options: RetrievalOptions | None) -> dict[str, Any] | None:
    """只存调用方给了的字段：worker 还原时缺的字段取默认值，合并顺序和当时一样。"""
    return None if options is None else options.model_dump(mode="json", exclude_unset=True)


async def _active_run_id(session: AsyncSession, kb_id: uuid.UUID) -> uuid.UUID | None:
    stmt = select(_RUN.id).where(_RUN.kb_id == kb_id, _RUN.status.in_(_ACTIVE_RUN))
    return (await session.execute(stmt.limit(1))).scalar_one_or_none()


async def _insert_run(session: AsyncSession, row: EvalRunTable) -> None:
    """在保存点里插入：并发提交撞上部分唯一索引时只回滚这一步，请求会话照常可用，再报冲突。"""
    try:
        async with session.begin_nested():
            session.add(row)
    except IntegrityError:
        existing = await _active_run_id(session, row.kb_id)
        if existing is None:
            raise
        raise eval_run_active(str(existing)) from None


async def _prune_finished_runs(session: AsyncSession, kb_id: uuid.UUID) -> None:
    """已结束的作业只留最近 EVAL_RUN_KEEP 条；未结束的那一条不算在内。"""
    finished = (_RUN.kb_id == kb_id, _RUN.status.in_(_FINISHED_RUN))
    newest = select(_RUN.id).where(*finished).order_by(_RUN.created_at.desc(), _RUN.id.desc())
    stmt = (
        delete(_RUN)
        .where(*finished, _RUN.id.not_in(newest.limit(EVAL_RUN_KEEP)))
        .execution_options(synchronize_session=False)
    )
    await session.execute(stmt)


async def submit_eval_run(
    ctx: EvalContext, options: RetrievalOptions | None, *, queue: TaskQueue
) -> EvalRunOut:
    """插入 queued 作业行、清理旧作业、记审计 → 提交 → 投递 run_eval_job。

    共享锁住知识库行，挡住并发的删库；库在删除中时 409 KNOWLEDGE_BASE_DELETING。
    这里只挡一条用例都没有的情况：用例全部失效要跑了才知道，记在作业上。
    """
    session = ctx.session
    await lock_kb(session, ctx.kb_id, exclusive=False)
    case_count = await _count_cases(session, ctx.kb_id)
    if case_count == 0:
        raise eval_cases_empty()
    active = await _active_run_id(session, ctx.kb_id)
    if active is not None:
        raise eval_run_active(str(active))
    row = EvalRunTable(
        kb_id=ctx.kb_id,
        status=EvalRunStatus.QUEUED.value,
        options=_stored_options(options),
        requested_by=ctx.principal.user_id,
        attempts=0,
    )
    await _insert_run(session, row)
    await _prune_finished_runs(session, ctx.kb_id)
    # 指标在作业行上，不进审计
    summary = {"run_id": str(row.id), "case_count": case_count}
    await ctx.audit.record(_event(ctx, ACTION_RUN, summary))
    await session.commit()
    await dispatch(queue, task_names.RUN_EVAL_JOB, row.id)
    return EvalRunOut.from_row(row)


async def list_eval_runs(
    session: AsyncSession, kb_id: uuid.UUID, *, cursor: str | None, limit: int
) -> CursorPage[EvalRunBriefOut]:
    """按提交时间倒序翻页；每条只带指标，完整报告看详情。"""
    page = await newest_first_page(
        session,
        EvalRunTable,
        [_RUN.kb_id == kb_id],
        keys=(_RUN.created_at, _RUN.id),
        cursor=cursor,
        limit=limit,
    )
    items = [EvalRunBriefOut.from_row(row) for row in page.rows]
    return page.to_page(items, lambda row: time_cursor(row.created_at, row.id))


async def get_eval_run(session: AsyncSession, kb_id: uuid.UUID, run_id: str) -> EvalRunOut:
    """作业不属于这个库时和不存在一样返回 404：路径里的库已过守卫，作业 id 不能借道越权。"""
    stmt = select(_RUN).where(_RUN.id == _run_uuid(run_id), _RUN.kb_id == kb_id)
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise eval_run_not_found()
    return EvalRunOut.from_row(row)
