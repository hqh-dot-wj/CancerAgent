"""命名空间归谁、发布者能不能改东西（docs/design/store-v1.md 4.3）。"""

from __future__ import annotations

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.enums import NamespaceStatus
from app.publishers.access import covering_namespaces, find_namespace_owner
from app.publishers.tables import NamespaceTable
from tests.support.accounts import add_publisher

pytestmark = [pytest.mark.integration, pytest.mark.security]
type Factory = async_sessionmaker[AsyncSession]


def test_covering_namespaces_stop_at_two_segments() -> None:
    assert covering_namespaces("com.example.tools.x") == [
        "com.example.tools.x",
        "com.example.tools",
        "com.example",
    ]
    assert covering_namespaces("com.example") == ["com.example"]


async def test_nearest_verified_namespace_wins(db: Factory) -> None:
    async with db() as session, session.begin():
        parent = await add_publisher(session, "parent", namespaces=("com.example",))
        child = await add_publisher(session, "child", namespaces=("com.example.tools",))
        assert await find_namespace_owner(session, "com.example") == parent.id
        assert await find_namespace_owner(session, "com.example.docs") == parent.id
        assert await find_namespace_owner(session, "com.example.tools.x") == child.id
        # 名字只是前缀相同的不算
        assert await find_namespace_owner(session, "com.example2") is None
        assert await find_namespace_owner(session, "com") is None


@pytest.mark.parametrize("status", [NamespaceStatus.PENDING, NamespaceStatus.REVOKED])
async def test_only_verified_namespaces_count(db: Factory, status: NamespaceStatus) -> None:
    async with db() as session, session.begin():
        await add_publisher(session, "parent", namespaces=("com.example",))
        await session.execute(update(NamespaceTable).values(status=status.value))
        assert await find_namespace_owner(session, "com.example") is None
