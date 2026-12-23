"""验证命名空间的任务（docs/design/store-v1.md 4.3）：只有 TXT 记录完全对得上才绑定。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import update

from app.enums import NamespaceStatus
from app.ids import utcnow
from app.jobs.context import JobContext, JobRun
from app.publishers.access import find_namespace_owner
from app.publishers.dns import DnsLookupError
from app.publishers.tables import NamespaceTable
from app.publishers.verification import handle_verify_namespace
from tests.support.accounts import add_publisher
from tests.support.audits import audit_rows
from tests.support.fakes import FakeTxtResolver

pytestmark = [pytest.mark.integration, pytest.mark.security]
NAMESPACE = "com.fresh.tools"
RECORD = "_agentpkg-challenge.tools.fresh.com"
VALUE = "agentpkg-verification=test-token"

type Meanwhile = Callable[[], Awaitable[None]]


@pytest.fixture
async def publisher_id(job_context: JobContext) -> str:
    """alpha 申领了 com.fresh.tools，还没验证。"""
    async with job_context.session_factory() as session, session.begin():
        publisher = await add_publisher(session, "alpha", namespaces=())
        now = utcnow()
        session.add(
            NamespaceTable(
                name=NAMESPACE,
                publisher_id=publisher.id,
                token="test-token",
                claimed_by="acc_test",
                claimed_at=now,
                expires_at=now + timedelta(days=7),
            )
        )
    return publisher.id


@pytest.fixture
def dns(job_context: JobContext) -> FakeTxtResolver:
    assert isinstance(job_context.dns, FakeTxtResolver)
    return job_context.dns


async def _run(ctx: JobContext, *, is_last: bool = False) -> None:
    payload = {"namespace": NAMESPACE}
    await handle_verify_namespace(ctx, JobRun(payload=payload, attempt=1, is_last=is_last))


async def _alter(ctx: JobContext, **values: Any) -> None:
    async with ctx.session_factory() as session, session.begin():
        stmt = update(NamespaceTable).where(NamespaceTable.name == NAMESPACE)
        await session.execute(stmt.values(**values))


async def _row(ctx: JobContext) -> NamespaceTable:
    async with ctx.session_factory() as session:
        row = await session.get(NamespaceTable, NAMESPACE)
    assert row is not None
    return row


async def test_matching_record_binds_the_namespace(
    job_context: JobContext, publisher_id: str, dns: FakeTxtResolver
) -> None:
    dns.records[RECORD] = ["v=spf1 -all", VALUE]
    await _run(job_context)
    assert dns.queries == [RECORD]
    row = await _row(job_context)
    assert (row.status, row.last_error) == ("verified", None)
    assert row.verified_at == row.last_checked_at is not None
    async with job_context.session_factory() as session:
        assert await find_namespace_owner(session, NAMESPACE) == publisher_id

    # 任务重跑一次：不再查，也不重复记审计
    await _run(job_context)
    assert dns.queries == [RECORD]
    (event,) = await audit_rows(job_context.session_factory, "namespace.verify")
    assert (event.actor_id, event.outcome) == ("system", "success")
    assert (event.target_type, event.target_id) == ("namespace", NAMESPACE)
    assert event.summary == {"publisher_id": publisher_id}


@pytest.mark.parametrize(
    ("values", "code", "reason"),
    [
        ([], "TXT_NOT_FOUND", "没有找到 TXT 记录"),
        (["agentpkg-verification=other"], "TXT_MISMATCH", "值不对"),
        ([f" {VALUE}"], "TXT_MISMATCH", "值不对"),
        ([f"{VALUE} "], "TXT_MISMATCH", "值不对"),
        ([VALUE.upper()], "TXT_MISMATCH", "值不对"),
        (["test-token"], "TXT_MISMATCH", "值不对"),
        ([f"{VALUE}x"], "TXT_MISMATCH", "值不对"),
    ],
)
async def test_anything_but_the_exact_value_stays_pending(
    job_context: JobContext,
    publisher_id: str,
    dns: FakeTxtResolver,
    values: list[str],
    code: str,
    reason: str,
) -> None:
    dns.records[RECORD] = values
    await _run(job_context)
    row = await _row(job_context)
    assert (row.status, row.verified_at) == ("pending", None)
    assert row.last_checked_at is not None
    assert reason in (row.last_error or "")
    (event,) = await audit_rows(job_context.session_factory, "namespace.verify")
    assert (event.actor_id, event.outcome, event.error_code) == ("system", "failed", code)

    # 改对了再验证就能通过，原因也清掉
    dns.records[RECORD] = [VALUE]
    await _run(job_context)
    row = await _row(job_context)
    assert (row.status, row.last_error) == ("verified", None)


async def test_record_on_the_parent_domain_does_not_count(
    job_context: JobContext, publisher_id: str, dns: FakeTxtResolver
) -> None:
    dns.records["_agentpkg-challenge.fresh.com"] = [VALUE]
    await _run(job_context)
    assert (await _row(job_context)).status == "pending"


@pytest.mark.parametrize(
    "change",
    [
        {"expires_at": utcnow() - timedelta(seconds=1)},
        {"status": NamespaceStatus.REVOKED.value},
        {"status": NamespaceStatus.VERIFIED.value, "verified_at": utcnow()},
    ],
)
async def test_closed_claims_end_without_a_lookup(
    job_context: JobContext, publisher_id: str, dns: FakeTxtResolver, change: dict[str, Any]
) -> None:
    await _alter(job_context, **change)
    dns.records[RECORD] = [VALUE]
    before = await _row(job_context)
    await _run(job_context)
    after = await _row(job_context)
    assert dns.queries == []
    assert (after.status, after.last_checked_at) == (before.status, None)


async def test_missing_namespace_ends_quietly(
    job_context: JobContext, dns: FakeTxtResolver
) -> None:
    await _run(job_context, is_last=True)
    assert dns.queries == []


async def test_dns_errors_are_retried_and_written_down_at_the_end(
    job_context: JobContext, publisher_id: str, dns: FakeTxtResolver
) -> None:
    dns.fail = True
    with pytest.raises(DnsLookupError):
        await _run(job_context)
    row = await _row(job_context)
    assert (row.last_checked_at, row.last_error) == (None, None)
    assert await audit_rows(job_context.session_factory) == []

    with pytest.raises(DnsLookupError):
        await _run(job_context, is_last=True)
    row = await _row(job_context)
    assert row.status == "pending"
    assert row.last_error is not None
    assert "DNS 查询出错" in row.last_error
    (event,) = await audit_rows(job_context.session_factory, "namespace.verify")
    assert (event.outcome, event.error_code) == ("failed", "DNS_LOOKUP_FAILED")


class SlowResolver(FakeTxtResolver):
    """查 DNS 的那段时间里，别人改了这个命名空间。"""

    def __init__(self, meanwhile: Meanwhile) -> None:
        super().__init__()
        self.records[RECORD] = [VALUE]
        self._meanwhile = meanwhile

    async def txt(self, name: str) -> list[str]:
        await self._meanwhile()
        return await super().txt(name)


def _with_dns(ctx: JobContext, dns: FakeTxtResolver) -> JobContext:
    return JobContext(
        settings=ctx.settings,
        session_factory=ctx.session_factory,
        storage=ctx.storage,
        checker=ctx.checker,
        dns=dns,
        signers=ctx.signers,
    )


@pytest.mark.parametrize("change", ["revoked", "reclaimed"])
async def test_changes_during_the_lookup_win(
    job_context: JobContext, publisher_id: str, change: str
) -> None:
    """查询中途被收回，或者过期以后被 beta 申领了：旧的结果不能算到新的头上。"""

    async def meanwhile() -> None:
        if change == "revoked":
            await _alter(job_context, status=NamespaceStatus.REVOKED.value)
            return
        async with job_context.session_factory() as session, session.begin():
            beta = await add_publisher(session, "beta", namespaces=())
        await _alter(job_context, publisher_id=beta.id, token="test-token-2")

    await _run(_with_dns(job_context, SlowResolver(meanwhile)))
    row = await _row(job_context)
    assert row.status == ("revoked" if change == "revoked" else "pending")
    assert (row.last_checked_at, row.verified_at) == (None, None)
    assert await audit_rows(job_context.session_factory) == []


async def test_parent_verified_by_someone_else_after_the_claim(
    job_context: JobContext, publisher_id: str, dns: FakeTxtResolver
) -> None:
    """申领以后上级认证给了 beta：下级已经归 beta，不能再绑给 alpha。"""
    async with job_context.session_factory() as session, session.begin():
        beta = await add_publisher(session, "beta", namespaces=("com.fresh",))
    dns.records[RECORD] = [VALUE]
    await _run(job_context)
    row = await _row(job_context)
    assert (row.status, "上级命名空间" in (row.last_error or "")) == ("pending", True)
    async with job_context.session_factory() as session:
        assert await find_namespace_owner(session, NAMESPACE) == beta.id
    (event,) = await audit_rows(job_context.session_factory, "namespace.verify")
    assert (event.outcome, event.error_code) == ("failed", "NAMESPACE_TAKEN")
