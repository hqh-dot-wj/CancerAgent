"""取发布者的行，改成员和邀请之前加的锁，作废一个人发出的邀请（docs/design/store-v1.md 4.2、4.3）。

成员和邀请的变动都先锁发布者那一行，再锁账号：「最后一个负责人移不走」「一个邀请只能接受一次」在并发下
也成立，大家顺序一样也就不会互相等死。key_share：只挡同样的变动，不挡引用这个发布者的新行（如上传）。
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.publishers.errors import publisher_not_found
from app.publishers.tables import PublisherInvitationTable, PublisherTable


async def find_publisher(session: AsyncSession, name: str) -> PublisherTable:
    row = await session.scalar(select(PublisherTable).where(PublisherTable.name == name))
    if row is None:
        raise publisher_not_found()
    return row


async def lock_publisher(session: AsyncSession, name: str) -> PublisherTable:
    return await _lock(session, PublisherTable.name == name)


async def lock_publisher_by_id(session: AsyncSession, publisher_id: str) -> PublisherTable:
    return await _lock(session, PublisherTable.id == publisher_id)


async def _lock(session: AsyncSession, match: ColumnElement[bool]) -> PublisherTable:
    stmt = select(PublisherTable).where(match).with_for_update(key_share=True)
    # 守卫已经读过这一行，等到锁以后要看新的值
    row = await session.scalar(stmt, execution_options={"populate_existing": True})
    if row is None:
        raise publisher_not_found()
    return row


async def cancel_invitations_by(session: AsyncSession, account_id: str) -> int:
    """作废这个人发出、还没人接受的邀请，返回几个。调用前要锁住他的账号。

    移除、停用一个人时用：不然他拿自己事先发好的邀请，换个邮箱就又进来了。
    """
    invitation = PublisherInvitationTable
    stmt = delete(invitation).where(
        invitation.created_by == account_id, invitation.accepted_at.is_(None)
    )
    return len((await session.scalars(stmt.returning(invitation.id))).all())
