"""签名状态和「立即重签」（docs/design/store-v1.md 4.9）。store-api 用，不碰签名器。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from tuf.api.metadata import Metadata, Root

from app.audit import Actor, AuditEvent, record
from app.enums import JobKind, JobStatus, TufRole
from app.jobs.queue import enqueue
from app.jobs.tables import JobTable
from app.tuf.releases import count_pending
from app.tuf.schemas import SigningRoleOut, SigningStatusOut
from app.tuf.tables import TufMetadataTable

SIGNING_JOBS = (JobKind.PUBLISH_CHANGES.value, JobKind.RESIGN.value)
UNFINISHED = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)
NEVER = datetime.min.replace(tzinfo=UTC)


async def _load_root(session: AsyncSession) -> Root | None:
    body = await session.scalar(
        select(TufMetadataTable.body)
        .where(
            TufMetadataTable.role == TufRole.ROOT.value, TufMetadataTable.published_at.is_not(None)
        )
        .order_by(TufMetadataTable.version.desc())
        .limit(1)
    )
    return Metadata[Root].from_bytes(body).signed if body is not None else None


async def _load_roles(session: AsyncSession) -> list[SigningRoleOut]:
    """四个角色都上线了才有；缺一个，说明第一次发布还没做完。不读 targets 的正文，它可能有几 MB。"""
    root = await _load_root(session)
    table = TufMetadataTable
    result = await session.execute(
        select(table.role, table.version, table.signed_at, table.expires_at)
        .where(table.published_at.is_not(None))
        .ext(distinct_on(table.role))
        .order_by(table.role, table.version.desc())
    )
    latest = {TufRole(row.role): row for row in result}
    if root is None or latest.keys() != set(TufRole):
        return []
    return [
        SigningRoleOut(
            role=role,
            version=latest[role].version,
            signed_at=latest[role].signed_at,
            expires_at=latest[role].expires_at,
            key_ids=list(root.get_delegated_role(role.value).keyids),
            threshold=root.get_delegated_role(role.value).threshold,
        )
        for role in TufRole
    ]


async def _is_busy(session: AsyncSession) -> bool:
    unfinished = select(JobTable.id).where(
        JobTable.kind.in_(SIGNING_JOBS), JobTable.status.in_(UNFINISHED)
    )
    return await session.scalar(unfinished.limit(1)) is not None


async def _find_last_error(session: AsyncSession) -> str | None:
    """发布和重签各看最近的一次。

    重签每小时都成功，不能盖掉发布的失败；发布成功了，说明签名器和存储都好了，之前重签的失败不再报。
    """
    result = await session.execute(
        select(JobTable.kind, JobTable.last_error, JobTable.updated_at)
        .where(
            JobTable.kind.in_(SIGNING_JOBS),
            or_(JobTable.status == JobStatus.DONE.value, JobTable.last_error.is_not(None)),
        )
        .ext(distinct_on(JobTable.kind))
        .order_by(JobTable.kind, JobTable.updated_at.desc(), JobTable.id.desc())
    )
    latest = {kind: (error, at) for kind, error, at in result}
    publish_error, published_at = latest.get(JobKind.PUBLISH_CHANGES.value, (None, NEVER))
    resign_error, resigned_at = latest.get(JobKind.RESIGN.value, (None, NEVER))
    return publish_error or (resign_error if resigned_at > published_at else None)


async def load_signing_status(session: AsyncSession) -> SigningStatusOut:
    return SigningStatusOut(
        roles=await _load_roles(session),
        pending_changes=await count_pending(session),
        busy=await _is_busy(session),
        last_error=await _find_last_error(session),
    )


async def request_resign(session: AsyncSession, actor: Actor) -> SigningStatusOut:
    await enqueue(session, JobKind.RESIGN)
    record(session, AuditEvent("signing.resign", actor, ("tuf", None)))
    return await load_signing_status(session)
