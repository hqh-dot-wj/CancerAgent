"""装包、升级、卸载这些接口连真数据库的场景（集成测试共用）：toolhub_pg_app 加上假的端口。

async with package_pg_scene(factory, settings) as scene:
    await scene.publish(function_package())       # 目录里有，仓库里能下载
    response = await scene.install(package)
    assert await scene.state() == …               # 库里和对象存储里的样子
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.core.outbox import OutboxEventTable
from app.iam.tables import ResourceGrantTable
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.tables import InstalledToolTable, ToolBindingTable, ToolOperationTable
from tests.helpers.agent_app import AgentTestApp
from tests.helpers.agentpkg import SamplePackage, catalog_rows, sync_state
from tests.helpers.knowledge_app import create_user
from tests.helpers.toolhub_admin_app import API, FakeReferences
from tests.helpers.toolhub_package_support import FakePorts
from tests.helpers.toolhub_pg_app import build_toolhub_pg_app

type Factory = async_sessionmaker[AsyncSession]

TOOLS = f"{API}/tools"
INSTALL = ("tool.read", "tool.manage", "tool.install")

_REFUSE_COMMIT = """
CREATE OR REPLACE FUNCTION refuse_commit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'commit refused by the test'; END $$
"""


@dataclass(frozen=True)
class PackageState:
    """工具中心里和包有关的全部内容，比较前后有没有变；全新的 PackageState() 就是什么都没有。"""

    tools: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    versions: dict[str, str] = field(default_factory=dict)  # 版本号 → 状态
    operations: dict[str, str] = field(default_factory=dict)  # 操作名 → 复核状态
    bindings: list[str] = field(default_factory=list)
    grants: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    archives: list[str] = field(default_factory=list)


def _tool_facts(row: InstalledToolTable) -> tuple[Any, ...]:
    return (row.package_version, row.sha256, row.status, row.version, row.timeout_ms)


@dataclass
class PackagePgScene:
    harness: AgentTestApp
    ports: FakePorts
    references: FakeReferences
    client: httpx.AsyncClient
    user_id: str

    @property
    def factory(self) -> Factory:
        return self.harness.factory

    async def publish(self, *packages: SamplePackage, **columns: Any) -> None:
        """同一个包的几个版本：目录里已发布，仓库里能下载。columns 覆盖 store_package 的列。"""
        await self.save(*catalog_rows(*packages, **columns))
        self.ports.publish(*packages)

    def disable_store(self) -> None:
        """改成没启用仓库：没有仓库客户端，同步过的目录还留着。"""
        self.harness.settings.toolhub_store_enabled = False
        self.harness.app.state.toolhub_packages = self.ports.ports(store_enabled=False)

    async def save(self, *rows: object) -> None:
        """写进库里，主键一样的换成新的。"""
        async with self.factory() as session:
            for row in rows:
                await session.merge(row)
                await session.flush()
            await session.commit()

    # ------------------------------------------------------------ 接口

    async def install(
        self, package: SamplePackage, *, headers: Mapping[str, str] | None = None, **fields: Any
    ) -> httpx.Response:
        body = package.install_body(**fields)
        return await self.client.post(f"{TOOLS}/install", json=body, headers=headers)

    async def installed(self, package: SamplePackage, *, enabled: bool = True) -> str:
        """发布、装好，再启用；返回工具 ID。"""
        await self.publish(package)
        response = await self.install(package)
        assert response.status_code == httpx.codes.CREATED, response.text
        tool_id: str = response.json()["id"]
        if enabled:
            started = await self.client.post(f"{TOOLS}/{tool_id}/enable")
            assert started.status_code == httpx.codes.OK, started.text
        return tool_id

    async def upgrade(self, tool_id: str, package: SamplePackage) -> httpx.Response:
        url = f"{TOOLS}/{tool_id}/package/upgrade"
        return await self.client.post(url, json=package.change_body())

    async def activate(self, tool_id: str, package: SamplePackage) -> httpx.Response:
        url = f"{TOOLS}/{tool_id}/package/activate"
        return await self.client.post(url, json=package.change_body())

    async def patch(self, tool_id: str, **changes: Any) -> httpx.Response:
        etag = (await self.client.get(f"{TOOLS}/{tool_id}")).json()["etag"]
        headers = {"If-Match": etag}
        return await self.client.patch(f"{TOOLS}/{tool_id}", json=changes, headers=headers)

    # ------------------------------------------------------------ 看结果

    async def rows[T](self, table: type[T]) -> list[T]:
        async with self.factory() as session:
            return list((await session.scalars(select(table))).all())

    async def tool(self, tool_id: str) -> InstalledToolTable:
        async with self.factory() as session:
            row = await session.get(InstalledToolTable, tool_id)
        assert row is not None
        return row

    async def archives(self, *packages: SamplePackage) -> list[str]:
        """这几个版本的行里记着的对象键，排法同 state().archives。"""
        keys = {row.version: row.object_key for row in await self.rows(ToolPackageVersionTable)}
        return sorted(keys[package.version] for package in packages)

    async def state(self) -> PackageState:
        tools = await self.rows(InstalledToolTable)
        versions = await self.rows(ToolPackageVersionTable)
        operations = await self.rows(ToolOperationTable)
        bindings = await self.rows(ToolBindingTable)
        grants = await self.rows(ResourceGrantTable)
        events = await self.rows(OutboxEventTable)
        return PackageState(
            tools={row.name: _tool_facts(row) for row in tools},
            versions={row.version: row.status for row in versions},
            operations={row.name: row.review_status for row in operations},
            bindings=sorted(row.id for row in bindings),
            grants=sorted(row.resource_id for row in grants),
            topics=sorted(row.topic for row in events),
            archives=sorted(self.ports.archives.objects),
        )

    async def audits(self, action: str) -> list[AuditLogTable]:
        """按时间排，成功和失败的都算。"""
        order = (AuditLogTable.at, AuditLogTable.id)
        stmt = select(AuditLogTable).where(AuditLogTable.action == action).order_by(*order)
        async with self.factory() as session:
            return list((await session.scalars(stmt)).all())

    async def failures(self) -> list[tuple[str, str | None]]:
        rows = await self.rows(AuditLogTable)
        return [(row.action, row.error_code) for row in rows if row.outcome == "failure"]

    # ------------------------------------------------------------ 数据库出错

    @asynccontextmanager
    async def refuse_commits(self) -> AsyncIterator[None]:
        """新的版本行都写得进去，到提交的时候才报错。"""
        trigger = (
            "CREATE CONSTRAINT TRIGGER refuse_commit AFTER INSERT ON tool_package_version "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION refuse_commit()"
        )
        await self._execute(_REFUSE_COMMIT, trigger)
        try:
            yield
        finally:
            await self._execute("DROP FUNCTION refuse_commit() CASCADE")

    async def _execute(self, *statements: str) -> None:
        async with self.factory() as session:
            for statement in statements:
                await session.execute(text(statement))
            await session.commit()


@asynccontextmanager
async def package_pg_scene(factory: Factory, settings: Settings) -> AsyncIterator[PackagePgScene]:
    enabled = settings.model_copy(update={"toolhub_store_enabled": True})
    harness, references = build_toolhub_pg_app(factory, enabled)
    ports = FakePorts()
    harness.app.state.toolhub_packages = ports.ports()
    try:
        user = await create_user(factory, "package-admin", permissions=INSTALL)
        client = await harness.login(user)
        scene = PackagePgScene(harness, ports, references, client, user.id)
        await scene.save(sync_state())
        yield scene
    finally:
        await harness.aclose()
