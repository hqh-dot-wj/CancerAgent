"""从仓库装的工具的仓储（真实 PostgreSQL，docs/design/store-v1.md 7.1–7.5）。

- SQL 实现过仓储的行为契约（tests/helpers/toolhub_package_contract.py），内存实现在单测里过；
- 库里的约束：一个包只装一份、一个工具只有一个当前版本、版本号不重复；删工具时版本跟着删；
- 装包的锁按包分：同一个包的排队，别的包不等。
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.toolhub.admin.context import SqlAdminStores
from app.toolhub.enums import PackageVersionStatus
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.repo.packages import SqlPackageStore
from tests.helpers.agentpkg import function_package, skill_package
from tests.helpers.pg_race import RACE_TIMEOUT_SECONDS, wait_for_lock_waiters
from tests.helpers.toolhub_package_contract import CONTRACT, ContractCase
from tests.helpers.toolhub_package_support import (
    InstalledPackage,
    installed_package,
    package_version,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]


class SqlHarness:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.stores = SqlAdminStores(session)

    async def seed(self, *rows: object) -> None:
        self.session.add_all(rows)
        await self.session.flush()


@pytest.mark.parametrize("case", CONTRACT, ids=lambda case: case.__name__)
async def test_sql_package_store(case: ContractCase, pg_session: AsyncSession) -> None:
    await case(SqlHarness(pg_session))


# ---------------------------------------------------------------- 库里的约束


async def _add(session: AsyncSession, installed: InstalledPackage) -> None:
    session.add(installed.tool)
    await session.flush()
    session.add_all(installed.rows)
    await session.flush()


async def _rejected(session: AsyncSession, row: object, constraint: str) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        async with session.begin_nested():
            session.add(row)
            await session.flush()


async def test_a_package_is_installed_once(pg_session: AsyncSession) -> None:
    package = function_package()
    await _add(pg_session, installed_package(package))
    again = installed_package(package, name="又一份").tool
    await _rejected(pg_session, again, "uq_installed_tool_package_id")


async def test_a_tool_has_one_current_version(pg_session: AsyncSession) -> None:
    installed = installed_package(function_package("1.0.0"))
    await _add(pg_session, installed)
    tool, newer = installed.tool, function_package("1.1.0")
    second = package_version(tool, newer, status=PackageVersionStatus.CURRENT)
    await _rejected(pg_session, second, "uq_tool_package_version_current")
    same = package_version(tool, function_package("1.0.0"))
    await _rejected(pg_session, same, "uq_tool_package_version_tool_version")
    pg_session.add(package_version(tool, newer))
    await pg_session.flush()


async def test_versions_go_with_the_tool(pg_session: AsyncSession) -> None:
    installed = installed_package(skill_package("1.0.0"))
    await _add(pg_session, installed)
    pg_session.add(package_version(installed.tool, skill_package("0.9.0")))
    await pg_session.flush()
    await pg_session.delete(installed.tool)
    await pg_session.flush()
    assert await pg_session.scalar(select(func.count(ToolPackageVersionTable.id))) == 0


# ---------------------------------------------------------------- 锁


async def test_the_package_lock_is_per_package(
    pg_session_factory: Factory, pg_engine: AsyncEngine
) -> None:
    async def lock(package_id: str) -> None:
        async with pg_session_factory() as session:
            await SqlPackageStore(session).lock_package(package_id)

    async with pg_session_factory() as holder:
        await SqlPackageStore(holder).lock_package("com.example/a")
        await asyncio.wait_for(lock("com.example/b"), RACE_TIMEOUT_SECONDS)
        waiting = asyncio.ensure_future(lock("com.example/a"))
        assert await wait_for_lock_waiters(pg_engine, 1, waiting) == 1
        await holder.rollback()
    await asyncio.wait_for(waiting, RACE_TIMEOUT_SECONDS)
