"""publish_changes、resign 任务（docs/design/store-v1.md 5.4）。改元数据的任务用锁串行。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.audit import SYSTEM_ACTOR, AuditEvent, record_detached
from app.enums import AuditOutcome
from app.jobs.context import JobContext, JobRun
from app.tuf.publishing import publish_changes
from app.tuf.resigning import resign_metadata
from app.tuf.state import MetadataLock, SigningContext, metadata_lock

SIGNING_FAILED = "SIGNING_FAILED"

type Work = Callable[[SigningContext, MetadataLock], Awaitable[None]]


async def _run_locked(ctx: JobContext, run: JobRun, action: str, work: Work) -> None:
    """成功由 work 自己记审计；重试到最后一次还是失败，才记一条失败。"""
    try:
        async with metadata_lock(ctx.session_factory) as lock:
            await work(SigningContext.of(ctx), lock)
    except Exception as exc:
        if run.is_last:
            event = AuditEvent(action, SYSTEM_ACTOR, ("tuf", None), {"error": type(exc).__name__})
            await record_detached(
                ctx.session_factory, event, outcome=AuditOutcome.FAILED, error_code=SIGNING_FAILED
            )
        raise


async def handle_publish_changes(ctx: JobContext, run: JobRun) -> None:
    await _run_locked(ctx, run, "signing.publish", publish_changes)


async def handle_resign(ctx: JobContext, run: JobRun) -> None:
    await _run_locked(ctx, run, "signing.resign", resign_metadata)
