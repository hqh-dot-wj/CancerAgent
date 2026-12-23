"""命名空间的申领、分配、请求验证和收回（docs/design/store-v1.md 4.3）。

- 负责人申领以后，在 DNS 里加上 TXT 记录再点验证，由后台任务去查（verification.py）；
- 仓库管理员分配的直接生效，保留的命名空间只能这样给；
- 申领是一条 INSERT … ON CONFLICT：几个发布者同时申领，数据库只让一个成功，别的 409。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.deps import CurrentAccount
from app.audit import AuditEvent, audit_denial, record
from app.config import StoreSettings
from app.crypto import new_token
from app.enums import JobKind, JobStatus, NamespaceStatus
from app.ids import utcnow
from app.jobs.queue import enqueue_verify_namespace
from app.jobs.tables import JobTable
from app.publishers.access import (
    covering_namespaces,
    find_namespace_owner,
    require_active_publisher,
)
from app.publishers.challenge import is_namespace, record_name, record_value
from app.publishers.errors import (
    namespace_claim_expired,
    namespace_invalid,
    namespace_not_found,
    namespace_reserved,
    namespace_taken,
)
from app.publishers.rows import find_publisher
from app.publishers.schemas import NamespaceOut
from app.publishers.tables import NamespaceTable, PublisherTable

_VERIFYING = exists().where(
    JobTable.kind == JobKind.VERIFY_NAMESPACE.value,
    JobTable.dedup_key == NamespaceTable.name,
    JobTable.status.in_((JobStatus.QUEUED.value, JobStatus.RUNNING.value)),
)


def _namespace_out(row: NamespaceTable, verifying: bool) -> NamespaceOut:
    pending = row.status == NamespaceStatus.PENDING
    return NamespaceOut(
        name=row.name,
        status=NamespaceStatus(row.status),
        record_name=record_name(row.name),
        record_value=record_value(row.token) if pending else None,
        verifying=pending and verifying,
        claimed_at=row.claimed_at,
        expires_at=row.expires_at if pending else None,
        verified_at=row.verified_at,
        last_checked_at=row.last_checked_at,
        last_error=row.last_error,
    )


async def list_all(session: AsyncSession, name: str) -> list[NamespaceOut]:
    """申领过期的、被收回的也列出来：负责人要看得到，才知道该重新申领。"""
    publisher = await find_publisher(session, name)
    rows = await session.execute(
        select(NamespaceTable, _VERIFYING)
        .where(NamespaceTable.publisher_id == publisher.id)
        .order_by(NamespaceTable.name)
    )
    return [_namespace_out(row, verifying) for row, verifying in rows]


async def _read_out(session: AsyncSession, namespace: str) -> NamespaceOut:
    await session.flush()
    stmt = select(NamespaceTable, _VERIFYING).where(NamespaceTable.name == namespace)
    row, verifying = (await session.execute(stmt)).one()
    return _namespace_out(row, verifying)


async def lock_namespace(session: AsyncSession, namespace: str) -> NamespaceTable | None:
    stmt = select(NamespaceTable).where(NamespaceTable.name == namespace).with_for_update()
    return await session.scalar(stmt, execution_options={"populate_existing": True})


def is_claim_open(row: NamespaceTable, now: datetime) -> bool:
    """申领了，还没验证，也没过期。"""
    return row.status == NamespaceStatus.PENDING and row.expires_at > now


async def is_covered_by_other(session: AsyncSession, namespace: str, publisher_id: str) -> bool:
    """离得最近的、已认证的上级属于别的发布者：这个命名空间已经归他了。"""
    parents = covering_namespaces(namespace)[1:]
    owner = await find_namespace_owner(session, parents[0]) if parents else None
    return owner is not None and owner != publisher_id


def _is_reserved(namespace: str, reserved: frozenset[str]) -> bool:
    """保留的命名空间和它的下级；上级也算，因为认证了上级就能往下级里传包。"""
    return any(_covers(item, namespace) or _covers(namespace, item) for item in reserved)


def _covers(parent: str, child: str) -> bool:
    return f"{child}.".startswith(f"{parent}.")


async def claim(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    account: CurrentAccount,
    name: str,
    *,
    namespace: str,
    settings: StoreSettings,
) -> NamespaceOut:
    """已经是这个发布者的，原样返回，令牌不变：重复提交不会让加好的 TXT 记录作废。"""
    if not is_namespace(namespace):
        raise namespace_invalid()
    publisher = await find_publisher(session, name)
    action = "namespace.assign" if account.is_admin else "namespace.claim"
    summary = {"publisher_id": publisher.id}
    event = AuditEvent(action, account.actor(), ("namespace", namespace), summary)
    async with audit_denial(session, factory, event):
        if not account.is_admin:
            require_active_publisher(account)
            if _is_reserved(namespace, settings.reserved_namespace_set()):
                raise namespace_reserved()
        if await is_covered_by_other(session, namespace, publisher.id):
            raise namespace_taken()
        changed = await _take(session, account, publisher, namespace=namespace, settings=settings)
    if changed:
        record(session, event)
    return await _read_out(session, namespace)


async def _take(
    session: AsyncSession,
    account: CurrentAccount,
    publisher: PublisherTable,
    *,
    namespace: str,
    settings: StoreSettings,
) -> bool:
    """写进新的申领；本来就是这个发布者的返回 False，属于别人的 409。"""
    now = utcnow()
    values: dict[str, Any] = {
        "publisher_id": publisher.id,
        "status": NamespaceStatus.PENDING.value,
        "token": new_token(),
        "claimed_by": account.id,
        "claimed_at": now,
        "expires_at": now + timedelta(days=settings.namespace_claim_ttl_days),
        "verified_at": None,
        "last_checked_at": None,
        "last_error": None,
    }
    is_pending = NamespaceTable.status == NamespaceStatus.PENDING.value
    is_free = or_(
        NamespaceTable.status == NamespaceStatus.REVOKED.value,
        and_(is_pending, NamespaceTable.expires_at <= now),
    )
    if account.is_admin:
        values |= {"status": NamespaceStatus.VERIFIED.value, "verified_at": now}
        # 发布者自己申领了还没验证的，管理员可以直接给他
        is_free = or_(is_free, and_(is_pending, NamespaceTable.publisher_id == publisher.id))
    stmt = insert(NamespaceTable).values(name=namespace, **values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[NamespaceTable.name],
        set_={column: stmt.excluded[column] for column in values},
        where=is_free,
    )
    if await session.scalar(stmt.returning(NamespaceTable.name)) is not None:
        return True
    owner = select(NamespaceTable.publisher_id).where(NamespaceTable.name == namespace)
    if await session.scalar(owner) != publisher.id:
        raise namespace_taken()
    return False


async def request_verification(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    account: CurrentAccount,
    namespace: str,
) -> NamespaceOut:
    """投递验证任务，已经在排队的不会再排一个。已经认证的不用再查。"""
    event = AuditEvent("namespace.verify", account.actor(), ("namespace", namespace))
    async with audit_denial(session, factory, event):
        membership = require_active_publisher(account)
        row = await lock_namespace(session, namespace)
        if row is None or row.publisher_id != membership.publisher_id:
            raise namespace_not_found()
        is_open = is_claim_open(row, utcnow())
        if not is_open and row.status != NamespaceStatus.VERIFIED:
            raise namespace_claim_expired()
    if is_open:
        await enqueue_verify_namespace(session, namespace)
    return await _read_out(session, namespace)


async def revoke(session: AsyncSession, admin: CurrentAccount, namespace: str) -> NamespaceOut:
    """收回以后谁都可以重新申领，包括原来的发布者，都要重新验证。"""
    row = await lock_namespace(session, namespace) if is_namespace(namespace) else None
    if row is None:
        raise namespace_not_found()
    if row.status != NamespaceStatus.REVOKED:
        summary = {"publisher_id": row.publisher_id, "status": row.status}
        row.status = NamespaceStatus.REVOKED.value
        target = ("namespace", namespace)
        record(session, AuditEvent("namespace.revoke", admin.actor(), target, summary))
    return await _read_out(session, namespace)
