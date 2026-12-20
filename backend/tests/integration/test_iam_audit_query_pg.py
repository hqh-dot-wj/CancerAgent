"""SqlAuditQueryStore 与 SqlAuditExportSource 在真实 PostgreSQL 上的行为。

覆盖：各筛选条件（含 LIKE 通配符转义）、同一时刻多条记录的键集翻页、total 上限、导出分批读取；
最后一个用例走真实的请求级事务依赖，确认导出在请求会话关闭之后仍能流式读出数据并留下导出审计。
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable, AuditOutcome
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.iam.api.audit import router
from app.iam.audit_query import (
    CSV_HEADER,
    EXPORT_MAX_ROWS,
    AuditLogFilter,
    AuditLogRecord,
    SqlAuditExportSource,
    SqlAuditQueryStore,
    audit_cursor,
)
from app.iam.deps import resolve_principal
from app.iam.ports import PageRequest
from app.iam.principal import Principal

BASE = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
MICRO = timedelta(microseconds=1)


def minutes(n: int) -> datetime:
    return BASE + timedelta(minutes=n)


def make_row(**overrides: Any) -> AuditLogTable:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "at": BASE,
        "actor_id": "u_admin",
        "actor_type": "user",
        "actor_name": "管理员",
        "action": "iam.user.create",
        "category": "iam",
        "outcome": "success",
        "summary": {},
    }
    values.update(overrides)
    return AuditLogTable(**values)


def newest_first(rows: list[AuditLogTable]) -> list[str]:
    return [str(row.id) for row in sorted(rows, key=lambda r: (r.at, r.id), reverse=True)]


def ids_of(records: list[AuditLogRecord]) -> list[str]:
    return [record.id for record in records]


@pytest.fixture
async def seeded(pg_session: AsyncSession) -> dict[str, str]:
    rows = {
        "create": make_row(at=minutes(0), actor_id="u_zhang", actor_name="张三"),
        "delete": make_row(
            at=minutes(1), actor_id="u_li", actor_name="李四", action="iam.user.delete"
        ),
        "login": make_row(
            at=minutes(2),
            actor_id=None,
            actor_type="anonymous",
            actor_name=None,
            action="auth.login",
            category="auth",
            outcome="failure",
            error_code="INVALID_CREDENTIALS",
        ),
        "denied": make_row(
            at=minutes(3),
            actor_id="u_wang",
            actor_name="Wang Wu",
            action="authz.denied",
            category="authz",
            outcome="denied",
        ),
        "grant": make_row(
            at=minutes(4),
            actor_id="u_zhang",
            actor_name="张三",
            action="iam.grant.set",
            resource_type="knowledge_base",
            resource_id="kb_1",
        ),
        "percent": make_row(at=minutes(5), actor_id="u_p", actor_name="100%达标"),
        "underscore": make_row(at=minutes(6), actor_id="u_u", actor_name="a_b"),
        "lookalike": make_row(at=minutes(7), actor_id="u_x", actor_name="aXb"),
        "backslash": make_row(at=minutes(8), actor_id="u_bs", actor_name="C:\\temp"),
    }
    pg_session.add_all(rows.values())
    await pg_session.flush()
    return {name: str(row.id) for name, row in rows.items()}


FILTER_CASES = [
    pytest.param(AuditLogFilter(actor="张"), {"create", "grant"}, id="actor-name-contains"),
    pytest.param(AuditLogFilter(actor="WANG"), {"denied"}, id="actor-name-ignores-case"),
    pytest.param(AuditLogFilter(actor="u_li"), {"delete"}, id="actor-id-exact"),
    pytest.param(AuditLogFilter(actor="%"), {"percent"}, id="percent-is-literal"),
    pytest.param(AuditLogFilter(actor="_"), {"underscore"}, id="underscore-is-literal"),
    pytest.param(AuditLogFilter(actor="a_b"), {"underscore"}, id="underscore-not-wildcard"),
    pytest.param(AuditLogFilter(actor="\\"), {"backslash"}, id="backslash-is-literal"),
    pytest.param(AuditLogFilter(category="auth"), {"login"}, id="category"),
    pytest.param(AuditLogFilter(action="iam.grant.set"), {"grant"}, id="action"),
    pytest.param(AuditLogFilter(outcome=AuditOutcome.DENIED), {"denied"}, id="outcome"),
    pytest.param(
        AuditLogFilter(resource_type="knowledge_base", resource_id="kb_1"), {"grant"}, id="resource"
    ),
    pytest.param(
        AuditLogFilter(since=minutes(1), until=minutes(3)),
        {"delete", "login"},
        id="since-inclusive-until-exclusive",
    ),
    pytest.param(
        AuditLogFilter(category="iam", actor="张", since=minutes(1)), {"grant"}, id="combined"
    ),
]


@pytest.mark.integration
@pytest.mark.parametrize(("filters", "expected"), FILTER_CASES)
async def test_filters_match_expected_rows(
    pg_session: AsyncSession,
    seeded: dict[str, str],
    filters: AuditLogFilter,
    expected: set[str],
) -> None:
    page = await SqlAuditQueryStore(pg_session).list_audit_logs(filters, PageRequest(limit=50))
    returned = set(ids_of(page.items))
    assert {name for name, row_id in seeded.items() if row_id in returned} == expected
    assert (page.total, page.total_capped, page.has_more) == (len(expected), False, False)


@pytest.mark.integration
async def test_records_carry_all_columns(pg_session: AsyncSession) -> None:
    row = make_row(
        at=BASE + MICRO,
        resource_type="knowledge_base",
        resource_id="kb_1",
        resource_name="产品手册",
        summary={"fields": ["name"], "before": {"name": "旧"}},
        ip="10.0.0.9",
        user_agent="Mozilla/5.0",
        request_id="req-1",
        trace_id="ab" * 16,
        error_code="SOME_ERROR",
    )
    pg_session.add(row)
    await pg_session.flush()
    page = await SqlAuditQueryStore(pg_session).list_audit_logs(
        AuditLogFilter(), PageRequest(limit=1)
    )
    [record] = page.items
    assert record == AuditLogRecord(
        id=str(row.id),
        at=BASE + MICRO,
        actor_id="u_admin",
        actor_type="user",
        actor_name="管理员",
        action="iam.user.create",
        category="iam",
        outcome="success",
        error_code="SOME_ERROR",
        resource_type="knowledge_base",
        resource_id="kb_1",
        resource_name="产品手册",
        summary={"fields": ["name"], "before": {"name": "旧"}},
        ip="10.0.0.9",
        user_agent="Mozilla/5.0",
        request_id="req-1",
        trace_id="ab" * 16,
    )


@pytest.mark.integration
async def test_keyset_pages_are_contiguous_across_identical_timestamps(
    pg_session: AsyncSession,
) -> None:
    # 四条同一时刻靠 id 定序；再加微秒级相邻的记录，确认游标时间精度不丢
    rows = [make_row(at=BASE) for _ in range(4)]
    rows += [make_row(at=BASE + MICRO), make_row(at=BASE + MICRO * 2), make_row(at=minutes(1))]
    pg_session.add_all(rows)
    await pg_session.flush()
    store = SqlAuditQueryStore(pg_session)

    seen: list[str] = []
    after = None
    has_more_flags: list[bool] = []
    for _ in range(len(rows)):
        page = await store.list_audit_logs(AuditLogFilter(), PageRequest(limit=3, after=after))
        seen += ids_of(page.items)
        has_more_flags.append(page.has_more)
        assert page.total == len(rows)
        if not page.has_more:
            break
        after = audit_cursor(page.items[-1])

    assert seen == newest_first(rows)
    assert has_more_flags == [True, True, False]


@pytest.mark.integration
async def test_keyset_respects_filters(pg_session: AsyncSession) -> None:
    rows = [make_row(at=minutes(i), category="auth" if i % 2 else "iam") for i in range(6)]
    pg_session.add_all(rows)
    await pg_session.flush()
    store = SqlAuditQueryStore(pg_session)
    filters = AuditLogFilter(category="auth")
    first = await store.list_audit_logs(filters, PageRequest(limit=2))
    second = await store.list_audit_logs(
        filters, PageRequest(limit=2, after=audit_cursor(first.items[-1]))
    )
    auth_rows = [row for row in rows if row.category == "auth"]
    assert ids_of(first.items) + ids_of(second.items) == newest_first(auth_rows)
    assert (first.has_more, second.has_more, second.total) == (True, False, len(auth_rows))


@pytest.mark.integration
async def test_total_counts_up_to_cap(pg_session: AsyncSession) -> None:
    pg_session.add_all([make_row(at=minutes(i)) for i in range(5)])
    await pg_session.flush()
    everything = AuditLogFilter()

    capped = await SqlAuditQueryStore(pg_session, total_cap=3).list_audit_logs(
        everything, PageRequest(limit=2)
    )
    assert (capped.total, capped.total_capped, capped.has_more, len(capped.items)) == (
        3,
        True,
        True,
        2,
    )

    exact = await SqlAuditQueryStore(pg_session, total_cap=5).list_audit_logs(
        everything, PageRequest(limit=10)
    )
    assert (exact.total, exact.total_capped, exact.has_more) == (5, False, False)

    filtered = await SqlAuditQueryStore(pg_session).list_audit_logs(
        AuditLogFilter(since=minutes(3)), PageRequest(limit=10)
    )
    assert (filtered.total, filtered.total_capped) == (2, False)


async def _commit_rows(
    factory: async_sessionmaker[AsyncSession], rows: list[AuditLogTable]
) -> None:
    # 导出数据源自己开会话，只看得到已提交的数据
    async with factory() as session:
        session.add_all(rows)
        await session.commit()


@pytest.mark.integration
async def test_export_source_reads_committed_rows_in_batches(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    iam_rows = [make_row(at=BASE) for _ in range(3)] + [make_row(at=minutes(i)) for i in (1, 2)]
    other = make_row(at=minutes(3), category="auth", action="auth.login")
    await _commit_rows(pg_session_factory, [*iam_rows, other])
    source = SqlAuditExportSource(pg_session_factory, batch_size=2)

    batches = [
        batch
        async for batch in source.stream_audit_logs(
            AuditLogFilter(category="iam"), max_rows=EXPORT_MAX_ROWS
        )
    ]
    assert [len(batch) for batch in batches] == [2, 2, 1]
    assert [record.id for batch in batches for record in batch] == newest_first(iam_rows)

    capped = [batch async for batch in source.stream_audit_logs(AuditLogFilter(), max_rows=3)]
    assert [len(batch) for batch in capped] == [2, 1]
    capped_ids = [record.id for batch in capped for record in batch]
    assert capped_ids == newest_first([*iam_rows, other])[:3]


@pytest.mark.integration
async def test_export_endpoint_streams_after_request_session_closed(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    seeded = [make_row(at=minutes(i)) for i in range(3)]
    await _commit_rows(pg_session_factory, seeded)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.state.settings = test_settings
    app.state.db = SimpleNamespace(session_factory=pg_session_factory)
    principal = Principal(
        user_id="u_auditor",
        username="auditor",
        display_name="审计员",
        permissions=frozenset({"audit.log.read", "audit.log.export"}),
    )
    app.dependency_overrides[resolve_principal] = lambda: principal

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        listed = await client.get("/api/admin/v1/audit/logs", params={"limit": 2})
        exported = await client.get(
            "/api/admin/v1/audit/logs/export", params={"outcome": "success"}
        )

    assert listed.status_code == HTTPStatus.OK
    assert (listed.json()["total"], listed.json()["has_more"]) == (3, True)
    assert exported.status_code == HTTPStatus.OK

    async with pg_session_factory() as session:
        result = await session.execute(
            select(AuditLogTable).where(AuditLogTable.action == "audit.log.export")
        )
        [audit_row] = result.scalars().all()
    assert (audit_row.category, audit_row.actor_id, audit_row.actor_name) == (
        "audit",
        "u_auditor",
        "审计员",
    )
    assert audit_row.summary == {"filters": {"outcome": "success"}}

    # 导出审计在流式输出之前已随请求事务提交，所以导出结果里也有它自己
    text = exported.content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    assert rows[0] == list(CSV_HEADER)
    exported_ids = {row[CSV_HEADER.index("记录 ID")] for row in rows[1:]}
    assert exported_ids == {str(row.id) for row in seeded} | {str(audit_row.id)}
