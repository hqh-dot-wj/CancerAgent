"""verify_namespace 任务：查 TXT 记录，对得上就绑定命名空间（docs/design/store-v1.md 4.3）。

- 查 DNS 时不开事务；查完锁住这一行再确认一次：中间可能被收回，或者过期以后被别人重新申领了；
- 没通过的只写原因，不改状态，负责人改好记录可以再验证；
- DNS 出错时抛异常，由任务队列重试，最后一次才写原因。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import SYSTEM_ACTOR, AuditEvent, record, record_detached
from app.enums import AuditOutcome, NamespaceStatus
from app.jobs.context import JobContext, JobRun
from app.publishers.challenge import record_name, record_value
from app.publishers.dns import DnsLookupError
from app.publishers.namespaces import is_claim_open, is_covered_by_other, lock_namespace
from app.publishers.tables import NamespaceTable

# 审计里的错误码 → 给负责人看的原因
REASONS: Mapping[str, str] = {
    "TXT_NOT_FOUND": "没有找到 TXT 记录，刚加的要过一会儿才能查到",
    "TXT_MISMATCH": "TXT 记录的值不对",
    "NAMESPACE_TAKEN": "上级命名空间已经属于别的发布者",
    "DNS_LOOKUP_FAILED": "DNS 查询出错，请稍后再试",
}


@dataclass(frozen=True, slots=True)
class _Claim:
    namespace: str
    token: str


async def handle_verify_namespace(ctx: JobContext, run: JobRun) -> None:
    claim = await _find_claim(ctx, run.payload["namespace"])
    if claim is None:
        return
    try:
        values = await ctx.dns.txt(record_name(claim.namespace))
    except DnsLookupError:
        if run.is_last:
            await _settle(ctx, claim, "DNS_LOOKUP_FAILED")
        raise
    await _settle(ctx, claim, _mismatch(claim, values))


async def _find_claim(ctx: JobContext, namespace: str) -> _Claim | None:
    async with ctx.session_factory() as session:
        row = await session.get(NamespaceTable, namespace)
    if row is None or not is_claim_open(row, ctx.clock()):
        return None
    return _Claim(namespace=row.name, token=row.token)


def _mismatch(claim: _Claim, values: list[str]) -> str | None:
    if record_value(claim.token) in values:
        return None
    return "TXT_MISMATCH" if values else "TXT_NOT_FOUND"


async def _settle(ctx: JobContext, claim: _Claim, problem: str | None) -> None:
    """problem 为空就是通过了。"""
    now = ctx.clock()
    async with ctx.session_factory() as session, session.begin():
        row = await lock_namespace(session, claim.namespace)
        if row is None or row.token != claim.token or not is_claim_open(row, now):
            return
        problem = problem or await _conflict(session, row)
        summary = {"publisher_id": row.publisher_id}
        event = AuditEvent("namespace.verify", SYSTEM_ACTOR, ("namespace", row.name), summary)
        _write_result(row, problem, now)
        if problem is None:
            record(session, event)
            return
    await record_detached(
        ctx.session_factory, event, outcome=AuditOutcome.FAILED, error_code=problem
    )


async def _conflict(session: AsyncSession, row: NamespaceTable) -> str | None:
    """申领之后，上级命名空间可能已经认证给别人了。"""
    is_taken = await is_covered_by_other(session, row.name, row.publisher_id)
    return "NAMESPACE_TAKEN" if is_taken else None


def _write_result(row: NamespaceTable, problem: str | None, now: datetime) -> None:
    row.last_checked_at = now
    row.last_error = None if problem is None else REASONS[problem]
    if problem is None:
        row.status = NamespaceStatus.VERIFIED.value
        row.verified_at = now
