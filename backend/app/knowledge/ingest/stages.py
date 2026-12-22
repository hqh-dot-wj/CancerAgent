"""入库阶段的认领、续租、推进与失败（docs/design/knowledge-v1.md 第 6.2 节）。

数据库是唯一的事实来源。每个阶段：认领租约 → 干活 → 凭租约提交（推进阶段）→ 提交事务后才投递下一步。

- 这里的写操作都是凭 lease_token 的条件 UPDATE，并且要求文档仍是 processing：租约被别人拿走、
  或者文档已被删除（deleting），写入就影响 0 行、返回 False，调用方回滚并放弃后续动作（不投递）。
- 函数只执行语句、不提交，事务由调用方掌握；run_claimed_stage 是给阶段任务用的完整流程。
- attempts 是当前阶段的认领次数：推进、失败时归零；续跑（处理完一批、重新投递自己）时可以归零，
  可重试错误时保留，用它判断重试是否用完。
- 阶段时间（stage_timings，knowledge-admin-v2.md 第 2.2 节）：认领时记开始时间和 runs，
  推进、收尾时记结束时间和耗时，时间的计算在 ingest/stage_timings.py。
- 失败改变了知识库的失败数：失败提交之后另起短事务刷新统计（app/knowledge/counts.py）。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.storage import ObjectNotFoundError
from app.core.utils import utcnow
from app.knowledge.counts import refresh_kb_counts
from app.knowledge.enums import DocumentStage, DocumentStatus
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.stage_timings import claimed_timings, finished_timings
from app.knowledge.ports import ObjectStorage, TaskQueue
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.tables import DocumentTable
from app.model_hub.domain import (
    EmbeddingDimensionMismatchError,
    ModelCredentialError,
    ModelGatewayError,
)

__all__ = [
    "MAX_STAGE_RETRIES",
    "StageClaim",
    "StageFailure",
    "TransientStageError",
    "advance_stage",
    "claim_stage",
    "complete_document",
    "describe_gateway_error",
    "fail_stage",
    "is_transient_gateway_error",
    "lock_claim",
    "read_object",
    "release_lease",
    "renew_lease",
    "run_claimed_stage",
    "send_task",
    "write_object",
]

logger = logging.getLogger(__name__)

# 和 BaseTask.max_retries 一致：可重试的错误最多重试 3 次，第 4 次认领仍失败才置为 failed
MAX_STAGE_RETRIES = 3
# 进程崩溃不会释放租约：认领次数超过这个数，说明每次都没跑完（如毒文件拖垮 worker），直接失败
MAX_STAGE_CLAIMS = MAX_STAGE_RETRIES + 1
ERROR_DETAIL_MAX_CHARS = 1024
_TOO_MANY_REQUESTS = 429
_SERVER_ERROR = 500

_PERMANENT_GATEWAY_ERRORS = (EmbeddingDimensionMismatchError, ModelCredentialError)

_INTERRUPTED_CODES: Mapping[DocumentStage, DocumentErrorCode] = {
    DocumentStage.PARSE: DocumentErrorCode.PARSE_FAILED,
    DocumentStage.OCR: DocumentErrorCode.OCR_FAILED,
    DocumentStage.FIGURE: DocumentErrorCode.FIGURE_FAILED,
    DocumentStage.CHUNK: DocumentErrorCode.PARSE_FAILED,
    DocumentStage.EMBED: DocumentErrorCode.EMBED_FAILED,
}


@dataclass(frozen=True, slots=True)
class StageClaim:
    """一次认领。token 是租约令牌，后续写入都凭它；attempts 是认领后的次数（含本次）。"""

    document_id: uuid.UUID
    kb_id: uuid.UUID
    stage: DocumentStage
    token: uuid.UUID
    attempts: int


class StageFailure(Exception):
    """不可重试的失败：文档以 code 失败，阶段不变。detail 给人看，不放异常原文、地址和密钥。"""

    def __init__(self, code: DocumentErrorCode | str, detail: str) -> None:
        super().__init__(str(code), detail)
        self.code = DocumentErrorCode(code)
        self.detail = detail


class TransientStageError(Exception):
    """可重试的错误（上游 429、5xx、超时、对象存储暂时不可用）。

    重试没用完时 run_claimed_stage 释放租约后把它原样抛出，任务壳登记了 autoretry_for，
    由 Celery 按 BaseTask 的退避重试；用完之后以 code 失败。参数只用 str，Celery 能序列化。
    """

    def __init__(self, code: DocumentErrorCode | str, detail: str) -> None:
        super().__init__(str(code), detail)
        self.code = DocumentErrorCode(code)
        self.detail = detail


def is_transient_gateway_error(exc: ModelGatewayError) -> bool:
    """上游 429、5xx（含连接失败、超时）可重试。

    维度不一致、密钥无效或欠费虽然以 502 报出，重试也没用，要人去改配置。
    """
    if isinstance(exc, _PERMANENT_GATEWAY_ERRORS):
        return False
    return exc.status_code == _TOO_MANY_REQUESTS or exc.status_code >= _SERVER_ERROR


def describe_gateway_error(exc: ModelGatewayError) -> str:
    """网关异常的标题和错误码；detail 可能带上游信息，不写进文档行。"""
    return f"{exc.title}（{exc.code}）"


# ---------------------------------------------------------------- 凭租约的条件写


def _held(claim: StageClaim) -> ColumnElement[bool]:
    doc = DocumentTable
    return and_(
        doc.id == claim.document_id,
        doc.lease_token == claim.token,
        doc.status == DocumentStatus.PROCESSING.value,
    )


def _lease_until(seconds: float) -> ColumnElement[Any]:
    return func.now() + timedelta(seconds=seconds)


async def _update_held(session: AsyncSession, claim: StageClaim, values: Mapping[str, Any]) -> bool:
    stmt = (
        update(DocumentTable)
        .where(_held(claim))
        .values(updated_at=func.now(), **values)
        .returning(DocumentTable.id)
        .execution_options(synchronize_session=False)
    )
    return (await session.execute(stmt)).first() is not None


async def claim_stage(
    session: AsyncSession,
    document_id: uuid.UUID,
    stage: DocumentStage,
    *,
    lease_seconds: float,
) -> StageClaim | None:
    """认领：文档是 processing、阶段对得上、没有有效租约时成功，attempts 加 1。调用方提交。

    返回 None 表示阶段已经变了或者别人正在做，直接返回即可，重复投递不会出错。
    同时记阶段的开始时间和 runs；build_started_at 为空（FAQ、网页导入直接建成 processing）时补上。
    """
    doc = DocumentTable
    token = uuid.uuid4()
    stmt = (
        update(doc)
        .where(
            doc.id == document_id,
            doc.status == DocumentStatus.PROCESSING.value,
            doc.stage == stage.value,
            or_(doc.lease_until.is_(None), doc.lease_until < func.now()),
        )
        .values(
            lease_token=token,
            lease_until=_lease_until(lease_seconds),
            attempts=doc.attempts + 1,
            build_started_at=func.coalesce(doc.build_started_at, func.now()),
            updated_at=func.now(),
        )
        .returning(doc.kb_id, doc.attempts, doc.stage_timings)
        .execution_options(synchronize_session=False)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    kb_id, attempts, timings = row
    claim = StageClaim(document_id, kb_id, stage, token, attempts)
    updated = claimed_timings(timings, stage.value, attempts=attempts, now=utcnow())
    if updated is not None:
        await _update_held(session, claim, {"stage_timings": updated})
    return claim


async def lock_claim(session: AsyncSession, claim: StageClaim) -> bool:
    """锁住文档行（FOR UPDATE）并确认租约仍在自己手里。文档级的写（写分块、收尾）先调它。"""
    stmt = select(DocumentTable.id).where(_held(claim)).with_for_update()
    return (await session.execute(stmt)).first() is not None


async def renew_lease(session: AsyncSession, claim: StageClaim, *, lease_seconds: float) -> bool:
    """长任务每处理完一批就续租：lease_until 改为 now() + lease_seconds。"""
    return await _update_held(session, claim, {"lease_until": _lease_until(lease_seconds)})


async def advance_stage(
    session: AsyncSession,
    claim: StageClaim,
    next_stage: DocumentStage,
    *,
    values: Mapping[str, Any] | None = None,
) -> bool:
    """提交：阶段推进到 next_stage，清空租约和错误，attempts 归零，记下这一阶段的结束时间。

    values 是同时要写的其他列（ORM 属性名，如 parse_report、page_count、build_version）。
    """
    timings = await _finished_stage_timings(session, claim, utcnow())
    if timings is None:
        return False
    base: dict[str, Any] = {
        "stage": next_stage.value,
        "lease_token": None,
        "lease_until": None,
        "attempts": 0,
        "error_code": None,
        "error_detail": None,
        "stage_timings": timings,
    }
    return await _update_held(session, claim, base | dict(values or {}))


async def _finished_stage_timings(
    session: AsyncSession, claim: StageClaim, now: datetime
) -> dict[str, Any] | None:
    """租约还在自己手里时，返回记上结束时间的 stage_timings；否则 None。"""
    stmt = select(DocumentTable.stage_timings).where(_held(claim))
    row = (await session.execute(stmt)).first()
    if row is None:
        return None
    return finished_timings(row[0], claim.stage.value, now=now)


async def complete_document(
    session: AsyncSession,
    claim: StageClaim,
    *,
    active_version: int,
    ready_at: datetime | None = None,
) -> bool:
    """收尾的最后一步：status = ready、stage = NULL，active_version 换成新版本。

    ready_at 由收尾（finalize.py）给出，同时是最后一个阶段的结束时间；不给时取当前时间。
    """
    ready_at = ready_at or utcnow()
    timings = await _finished_stage_timings(session, claim, ready_at)
    if timings is None:
        return False
    values: dict[str, Any] = {
        "status": DocumentStatus.READY.value,
        "stage": None,
        "active_version": active_version,
        "build_version": None,
        "lease_token": None,
        "lease_until": None,
        "attempts": 0,
        "error_code": None,
        "error_detail": None,
        "stage_timings": timings,
        "ready_at": ready_at,
    }
    return await _update_held(session, claim, values)


async def release_lease(
    session: AsyncSession,
    claim: StageClaim,
    *,
    hold_seconds: float | None = None,
    reset_attempts: bool = False,
) -> bool:
    """放开租约，阶段不变，之后谁都可以重新认领。

    - hold_seconds：lease_until 设为 now() + hold_seconds，在那之前没人能认领，巡检也不补投
      （OCR 轮询的等待期用它）；为 None 时清空。
    - reset_attempts：取得了进展（如向量化做完一批、重新投递自己）时归零；可重试错误时保留。
    """
    values: dict[str, Any] = {
        "lease_token": None,
        "lease_until": _lease_until(hold_seconds) if hold_seconds else None,
    }
    if reset_attempts:
        values["attempts"] = 0
    return await _update_held(session, claim, values)


async def fail_stage(
    session: AsyncSession, claim: StageClaim, code: DocumentErrorCode, detail: str
) -> bool:
    """失败：status = failed，写 error_code、error_detail，阶段不变；租约清空、attempts 归零。"""
    values: dict[str, Any] = {
        "status": DocumentStatus.FAILED.value,
        "error_code": code.value,
        "error_detail": detail[:ERROR_DETAIL_MAX_CHARS],
        "lease_token": None,
        "lease_until": None,
        "attempts": 0,
    }
    return await _update_held(session, claim, values)


# ---------------------------------------------------------------- 投递与对象存储


async def send_task(
    queue: TaskQueue,
    name: str,
    *args: str | int | uuid.UUID,
    countdown: float | None = None,
) -> bool:
    """事务提交之后调用。投递失败只记日志、不报错：巡检会补投。name 只用 task_names 里的常量。"""
    plain = [str(arg) if isinstance(arg, uuid.UUID) else arg for arg in args]
    sent = await queue.send(name, plain, countdown=countdown)
    if not sent:
        logger.warning("任务投递失败，等巡检补投: %s %s", name, plain)
    return sent


async def read_object(storage: ObjectStorage, key: str, *, missing: str) -> bytes:
    """对象不存在：StageFailure(STORAGE_ERROR, missing)；其余异常按存储暂时不可用，可重试。"""
    try:
        return await storage.get_bytes(key)
    except ObjectNotFoundError as exc:
        raise StageFailure(DocumentErrorCode.STORAGE_ERROR, missing) from exc
    except Exception as exc:
        logger.warning("读对象失败: %s", key, exc_info=True)
        raise TransientStageError(DocumentErrorCode.STORAGE_ERROR, "对象存储暂时不可用") from exc


async def write_object(storage: ObjectStorage, key: str, data: bytes, *, content_type: str) -> None:
    """写失败一律按存储暂时不可用处理，可重试。"""
    try:
        await storage.put_bytes(key, data, content_type=content_type)
    except Exception as exc:
        logger.warning("写对象失败: %s", key, exc_info=True)
        raise TransientStageError(DocumentErrorCode.STORAGE_ERROR, "对象存储暂时不可用") from exc


# ---------------------------------------------------------------- 阶段任务的完整流程


async def _fail(
    ctx: KnowledgeWorkerContext, claim: StageClaim, code: DocumentErrorCode, detail: str
) -> None:
    async with ctx.session_factory() as session:
        failed = await fail_stage(session, claim, code, detail)
        if failed:
            await session.commit()
    if failed:
        logger.warning("文档 %s 在 %s 阶段失败: %s", claim.document_id, claim.stage, code)
        await refresh_kb_counts(ctx.session_factory, [claim.kb_id])


async def _retry_or_fail(
    ctx: KnowledgeWorkerContext, claim: StageClaim, error: TransientStageError
) -> None:
    if claim.attempts > MAX_STAGE_RETRIES:
        await _fail(ctx, claim, error.code, error.detail + "，重试后仍失败")
        return
    async with ctx.session_factory() as session:
        released = await release_lease(session, claim)
        await session.commit()
    if released:
        logger.info("文档 %s 的 %s 阶段遇到可重试错误，稍后重试", claim.document_id, claim.stage)
        raise error


async def run_claimed_stage(
    ctx: KnowledgeWorkerContext,
    document_id: uuid.UUID,
    stage: DocumentStage,
    work: Callable[[StageClaim], Awaitable[None]],
) -> None:
    """认领 → work(claim) → 处理失败。work 负责自己的写库、凭租约提交和提交后的投递。

    - 认领失败直接返回；认领次数超过 MAX_STAGE_CLAIMS（每次都没跑完）直接失败。
    - work 抛 StageFailure：文档以它的 code 失败。
    - work 抛 TransientStageError：认领次数不超过 MAX_STAGE_RETRIES 时释放租约（保留 attempts）
      并原样抛出，交给 Celery 重试；否则以它的 code 失败。
    - 其他异常原样抛出，租约到期后由巡检补投。
    """
    async with ctx.session_factory() as session:
        claim = await claim_stage(
            session, document_id, stage, lease_seconds=ctx.settings.knowledge_lease_seconds
        )
        await session.commit()
    if claim is None:
        logger.info("文档 %s 的 %s 阶段没有认领到：阶段已变或正在执行", document_id, stage)
        return
    if claim.attempts > MAX_STAGE_CLAIMS:
        await _fail(ctx, claim, _INTERRUPTED_CODES[stage], "多次执行都没有完成")
        return
    try:
        await work(claim)
    except StageFailure as failure:
        await _fail(ctx, claim, failure.code, failure.detail)
    except TransientStageError as error:
        await _retry_or_fail(ctx, claim, error)
    else:
        await _refresh_if_failed(ctx, claim)


async def _refresh_if_failed(ctx: KnowledgeWorkerContext, claim: StageClaim) -> None:
    """work 自己把文档置为失败（如 OCR 作业失败、超时）时，同样刷新知识库的失败数。"""
    doc = DocumentTable
    stmt = select(doc.id).where(
        doc.id == claim.document_id, doc.status == DocumentStatus.FAILED.value
    )
    async with ctx.session_factory() as session:
        failed = (await session.execute(stmt)).first() is not None
    if failed:
        await refresh_kb_counts(ctx.session_factory, [claim.kb_id])
