"""包、审核、吊销的接口测试共用的场景：两个发布者、两个审核员，各有一个登录好的客户端。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import httpx
from sqlalchemy import event, select

from app.accounts.tables import StoreAccountTable
from app.audit import StoreAuditEventTable
from app.enums import StaffRole
from app.jobs.tables import JobTable
from app.packages.tables import PackageVersionTable
from app.publishers.tables import PublisherTable
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher, add_staff


@dataclass(frozen=True)
class Caller:
    account: StoreAccountTable
    http: httpx.AsyncClient


@dataclass(frozen=True)
class Stage:
    """owner 属于 publisher（com.example），stranger 属于 other（com.other）；reviewer、colleague 是
    审核员，admin 是仓库管理员。"""

    api: StoreApi
    publisher: PublisherTable
    other: PublisherTable
    owner: Caller
    stranger: Caller
    reviewer: Caller
    colleague: Caller
    admin: Caller

    async def version(self, version_id: str) -> PackageVersionTable:
        async with self.api.db() as session:
            row = await session.get(PackageVersionTable, version_id)
        assert row is not None
        return row

    async def events(self, action: str) -> list[StoreAuditEventTable]:
        """某个动作的审计，先发生的在前。"""
        table = StoreAuditEventTable
        async with self.api.db() as session:
            stmt = select(table).where(table.action == action).order_by(table.id)
            return list(await session.scalars(stmt))

    async def jobs(self) -> list[tuple[str, dict[str, object], int]]:
        """排着队的任务：(种类, payload, 优先级)。"""
        async with self.api.db() as session:
            rows = await session.scalars(select(JobTable).order_by(JobTable.id))
            return [(row.kind, row.payload, row.priority) for row in rows]

    @contextmanager
    def counting_statements(self) -> Iterator[list[str]]:
        """with 里面 store-api 发给数据库的语句。"""
        statements: list[str] = []

        def remember(_conn: object, _cursor: object, statement: str, *_: object) -> None:
            statements.append(statement)

        engine = self.api.app.state.db.engine.sync_engine
        event.listen(engine, "before_cursor_execute", remember)
        try:
            yield statements
        finally:
            event.remove(engine, "before_cursor_execute", remember)


async def set_stage(api: StoreApi) -> Stage:
    async with api.db() as session, session.begin():
        publisher = await add_publisher(session)
        other = await add_publisher(session, "other", namespaces=("com.other",))
        owner = await add_member(session, publisher)
        stranger = await add_member(session, other)
        reviewer = await add_staff(session)
        colleague = await add_staff(session)
        admin = await add_staff(session, StaffRole.ADMIN)
    return Stage(
        api=api,
        publisher=publisher,
        other=other,
        owner=Caller(owner, await api.sign_in(owner)),
        stranger=Caller(stranger, await api.sign_in(stranger)),
        reviewer=Caller(reviewer, await api.sign_in(reviewer)),
        colleague=Caller(colleague, await api.sign_in(colleague)),
        admin=Caller(admin, await api.sign_in(admin)),
    )
