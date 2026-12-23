"""仓库管理员管理发布者：列表、详情、新建、改名、停用和启用（docs/design/store-v1.md 4.3、4.9）。"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import ColumnElement, Row, Select, func, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.deps import CurrentAccount
from app.audit import AuditEvent, audit_denial, record
from app.config import StoreSettings
from app.enums import ActiveStatus, MemberRole, NamespaceStatus
from app.packages.tables import PackageTable
from app.pagination import CursorPage, decode_time_cursor, keyset_after, make_page
from app.publishers.errors import publisher_exists, publisher_not_found
from app.publishers.invitations import add_invitation
from app.publishers.rows import lock_publisher
from app.publishers.schemas import (
    InvitationCreate,
    PublisherCreate,
    PublisherCreatedOut,
    PublisherOut,
    PublisherUpdate,
)
from app.publishers.tables import NamespaceTable, PublisherMemberTable, PublisherTable

type PublisherRow = Row[PublisherTable, int, int, list[str]]


@dataclass(frozen=True, slots=True)
class PublisherFilter:
    q: str | None = None
    status: ActiveStatus | None = None

    def conditions(self) -> list[ColumnElement[bool]]:
        found: list[ColumnElement[bool]] = []
        if self.q:
            name = PublisherTable.name.icontains(self.q, autoescape=True)
            display_name = PublisherTable.display_name.icontains(self.q, autoescape=True)
            found.append(or_(name, display_name))
        if self.status is not None:
            found.append(PublisherTable.status == self.status.value)
        return found


def _publishers() -> Select[PublisherTable, int, int, list[str]]:
    """发布者、成员数、包数、已认证的命名空间，一次查完。没有命名空间时最后一列是空的。"""
    members = (
        select(func.count())
        .select_from(PublisherMemberTable)
        .where(PublisherMemberTable.publisher_id == PublisherTable.id)
    )
    packages = (
        select(func.count())
        .select_from(PackageTable)
        .where(PackageTable.publisher_id == PublisherTable.id)
    )
    namespaces = select(
        func.array_agg(aggregate_order_by(NamespaceTable.name, NamespaceTable.name))
    ).where(
        NamespaceTable.publisher_id == PublisherTable.id,
        NamespaceTable.status == NamespaceStatus.VERIFIED.value,
    )
    return select(
        PublisherTable,
        members.correlate(PublisherTable).scalar_subquery(),
        packages.correlate(PublisherTable).scalar_subquery(),
        namespaces.correlate(PublisherTable).scalar_subquery(),
    )


def _publisher_out(row: PublisherRow) -> PublisherOut:
    publisher, member_count, package_count, namespaces = row
    return PublisherOut(
        name=publisher.name,
        display_name=publisher.display_name,
        status=ActiveStatus(publisher.status),
        member_count=member_count,
        package_count=package_count,
        namespaces=namespaces or [],
        is_new=publisher.first_approved_at is None,
        created_at=publisher.created_at,
    )


async def list_page(
    session: AsyncSession, where: PublisherFilter, *, cursor: str | None, limit: int
) -> CursorPage[PublisherOut]:
    """新建的在前。"""
    conditions = where.conditions()
    counting = select(func.count()).select_from(PublisherTable).where(*conditions)
    order = (PublisherTable.created_at, PublisherTable.id)
    stmt = _publishers().where(*conditions).order_by(*(column.desc() for column in order))
    if cursor is not None:
        stmt = stmt.where(keyset_after(order, decode_time_cursor(cursor)))
    return make_page(
        (await session.execute(stmt.limit(limit + 1))).all(),
        limit,
        await session.scalar(counting) or 0,
        cursor_of=lambda row: (row[0].created_at.isoformat(), row[0].id),
        view=_publisher_out,
    )


async def read(session: AsyncSession, name: str) -> PublisherOut:
    row = (await session.execute(_publishers().where(PublisherTable.name == name))).one_or_none()
    if row is None:
        raise publisher_not_found()
    return _publisher_out(row)


async def _read_out(session: AsyncSession, publisher_id: str) -> PublisherOut:
    await session.flush()
    row = (await session.execute(_publishers().where(PublisherTable.id == publisher_id))).one()
    return _publisher_out(row)


async def create(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    admin: CurrentAccount,
    *,
    body: PublisherCreate,
    settings: StoreSettings,
) -> PublisherCreatedOut:
    """同时邀请第一个负责人；邀请发不出去，发布者也不建。"""
    summary = {"name": body.name, "owner_email": body.owner_email}
    refused = AuditEvent("publisher.create", admin.actor(), ("publisher", None), summary)
    owner = InvitationCreate(email=body.owner_email, role=MemberRole.OWNER)
    async with audit_denial(session, factory, refused):
        publisher = await _insert(session, admin, body)
        invitation = await add_invitation(session, admin, publisher, body=owner, settings=settings)
    target = ("publisher", publisher.id)
    record(session, AuditEvent("publisher.create", admin.actor(), target, summary))
    return PublisherCreatedOut(
        publisher=await _read_out(session, publisher.id), invitation=invitation
    )


async def _insert(
    session: AsyncSession, admin: CurrentAccount, body: PublisherCreate
) -> PublisherTable:
    stmt = (
        insert(PublisherTable)
        .values(name=body.name, display_name=body.display_name, created_by=admin.id)
        .on_conflict_do_nothing(index_elements=[PublisherTable.name])
        .returning(PublisherTable)
    )
    publisher = await session.scalar(stmt)
    if publisher is None:
        raise publisher_exists()
    return publisher


async def update(
    session: AsyncSession, admin: CurrentAccount, name: str, body: PublisherUpdate
) -> PublisherOut:
    """停用以后不能上传、改成员、申领命名空间，已经发布的版本不受影响。"""
    publisher = await lock_publisher(session, name)
    target = ("publisher", publisher.id)
    if body.display_name is not None and body.display_name != publisher.display_name:
        summary = {"display_name": body.display_name, "previous": publisher.display_name}
        publisher.display_name = body.display_name
        record(session, AuditEvent("publisher.update", admin.actor(), target, summary))
    if body.status is not None and body.status != publisher.status:
        publisher.status = body.status.value
        is_active = body.status is ActiveStatus.ACTIVE
        action = "publisher.enable" if is_active else "publisher.disable"
        record(session, AuditEvent(action, admin.actor(), target))
    return await _read_out(session, publisher.id)
