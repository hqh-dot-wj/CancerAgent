"""一个签名仓库和连着它的平台数据库（docs/design/store-v1.md 第 6 节），集成测试共用。

    async def test_…(scene: StoreScene) -> None:
        scene.repo.publish(package)
        assert await scene.sync() == SyncOutcome.SUCCEEDED
        tool = await scene.install(package)          # 直接写库，当作装好并启用了
        async with store_api(scene) as api:
            await api.get("/packages", q="文本")       # 后台的 /store 接口，连着同一个仓库

夹具在用它的测试文件里写：serve_store() 给仓库，pg_session_factory 给数据库。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.core.locking import DistributedLockManager
from app.core.outbox import OutboxEventTable
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.packages.ports import PackagePorts
from app.toolhub.store_client.client import build_store_client
from app.toolhub.store_client.sync import SyncOutcome, run_store_sync
from app.toolhub.store_tables import SYNC_STATE_ID, StoreSyncStateTable
from app.toolhub.tables import InstalledToolTable
from tests.conftest import FakeAsyncRedis
from tests.helpers.agentpkg import SamplePackage
from tests.helpers.knowledge_app import create_user
from tests.helpers.toolhub_admin_app import API
from tests.helpers.toolhub_package_support import (
    FakeArchives,
    FakeRuntimes,
    installed_package,
    package_version,
)
from tests.helpers.toolhub_pg_app import build_toolhub_pg_app
from tests.helpers.tuf_repo import StoreServer, TufRepo, sync_deps


@dataclass
class StoreScene:
    store: StoreServer
    settings: Settings
    factory: async_sessionmaker[AsyncSession]
    redis: FakeAsyncRedis = field(default_factory=FakeAsyncRedis)

    @property
    def repo(self) -> TufRepo:
        return self.store.repo

    async def sync(self, *, force: bool = True) -> SyncOutcome:
        deps = sync_deps(self.settings, self.factory, redis=self.redis)
        return await run_store_sync(deps, force=force)

    # ------------------------------------------------------------ 看库

    async def state(self) -> StoreSyncStateTable:
        async with self.factory() as session:
            return await session.get_one(StoreSyncStateTable, SYNC_STATE_ID)

    async def set_state(self, **columns: Any) -> None:
        async with self.factory() as session:
            await session.execute(update(StoreSyncStateTable).values(**columns))
            await session.commit()

    async def rows[T](self, table: type[T], *order: Any) -> list[T]:
        async with self.factory() as session:
            return list((await session.execute(select(table).order_by(*order))).scalars())

    async def audits(self) -> list[AuditLogTable]:
        return await self.rows(AuditLogTable, AuditLogTable.at)

    async def events(self) -> list[OutboxEventTable]:
        return await self.rows(OutboxEventTable, OutboxEventTable.created_at)

    # ------------------------------------------------------------ 已安装的工具

    async def install(
        self, current: SamplePackage, *retained: SamplePackage, **columns: Any
    ) -> InstalledToolTable:
        """当作装好并启用了 current，另外保留着 retained 几个版本。columns 覆盖工具的列。"""
        installed = installed_package(current, **columns)
        others = [package_version(installed.tool, package) for package in retained]
        async with self.factory() as session:
            session.add(installed.tool)
            await session.flush()
            session.add_all([*installed.rows, *others])
            await session.commit()
        return installed.tool

    async def tool(self, tool_id: str) -> InstalledToolTable:
        async with self.factory() as session:
            return await session.get_one(InstalledToolTable, tool_id)

    async def versions(self, tool_id: str) -> dict[str, str]:
        """保留着的版本号 → 状态。"""
        rows = await self.rows(ToolPackageVersionTable)
        return {row.version: row.status for row in rows if row.tool_id == tool_id}


# ---------------------------------------------------------------- 后台接口


@dataclass
class FakeSyncQueue:
    """记下投递的任务；accepts 为假时像消息队列连不上。"""

    accepts: bool = True
    sent: list[tuple[str, dict[str, bool]]] = field(default_factory=list)

    async def send(self, name: str, *, kwargs: Mapping[str, bool]) -> bool:
        if self.accepts:
            self.sent.append((name, dict(kwargs)))
        return self.accepts


@dataclass
class StoreApi:
    app: FastAPI
    client: httpx.AsyncClient
    queue: FakeSyncQueue
    archives: FakeArchives  # 安装时制品写到这里

    async def get(self, path: str, **params: Any) -> httpx.Response:
        return await self.client.get(f"{API}/store{path}", params=params)

    async def post_sync(self) -> httpx.Response:
        return await self.client.post(f"{API}/store/sync")


@asynccontextmanager
async def store_api(
    scene: StoreScene, *, permissions: Collection[str] = ("tool.read", "tool.install")
) -> AsyncIterator[StoreApi]:
    """和 scene 用同一个仓库、数据库和同步锁；下载走真的 TrustedStoreClient。"""
    harness, _ = build_toolhub_pg_app(scene.factory, scene.settings)
    queue = FakeSyncQueue()
    harness.app.state.redis.locks = DistributedLockManager(scene.redis)
    harness.app.state.task_queue = queue
    archives = FakeArchives()
    harness.app.state.toolhub_packages = PackagePorts(
        store=build_store_client(scene.settings, scene.factory),
        runtimes=FakeRuntimes(),
        archives=archives,
    )
    user = await create_user(scene.factory, "store-admin", permissions=permissions)
    try:
        yield StoreApi(harness.app, await harness.login(user), queue, archives)
    finally:
        await harness.aclose()
