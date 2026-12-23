"""别的模块问发布者模块的两件事：发布者还能不能改东西，一个命名空间归谁（4.3）。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.deps import CurrentAccount, Membership
from app.enums import ActiveStatus, NamespaceStatus
from app.errors import forbidden
from app.publishers.errors import publisher_disabled
from app.publishers.tables import NamespaceTable

NAMESPACE_MIN_SEGMENTS = 2


def require_active_publisher(account: CurrentAccount) -> Membership:
    """上传、撤回、申领这类写操作：账号要属于一个没停用的发布者。"""
    membership = account.membership
    if membership is None:
        raise forbidden()
    if membership.publisher_status != ActiveStatus.ACTIVE.value:
        raise publisher_disabled()
    return membership


def covering_namespaces(namespace: str) -> list[str]:
    """命名空间自己和它的各级上级：com.example.tools → [com.example.tools, com.example]。"""
    segments = namespace.split(".")
    ends = range(len(segments), NAMESPACE_MIN_SEGMENTS - 1, -1)
    return [".".join(segments[:end]) for end in ends]


async def find_namespace_owner(
    session: AsyncSession, namespace: str, *, lock: bool = False
) -> str | None:
    """已认证的命名空间归哪个发布者（ID）：先看自己，再逐级看上级，离得近的优先。

    上传时 lock 为真，加共享锁：命名空间收回完了以后，不会再多出一个版本。
    """
    names = covering_namespaces(namespace)
    stmt = select(NamespaceTable.name, NamespaceTable.publisher_id).where(
        NamespaceTable.name.in_(names),
        NamespaceTable.status == NamespaceStatus.VERIFIED.value,
    )
    rows = (await session.execute(stmt.with_for_update(read=True) if lock else stmt)).all()
    owners = {row.name: row.publisher_id for row in rows}
    return next((owners[name] for name in names if name in owners), None)
