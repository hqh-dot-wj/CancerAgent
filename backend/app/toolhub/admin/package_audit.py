"""装包、升级、切换的审计和指标（docs/design/store-v1.md 7.8）。

- 失败审计和别的工具接口一样，记 400、409、502。制品本身有问题的三种每次都记，不按「同一个人同样的
  操作每分钟一条」节流：安装时还没有工具 ID，接着装另一个包会被当成重复的漏掉；
- 摘要里放包 ID、版本、等级和权限的变化，不放仓库的地址；
- 指标 ap_toolhub_package_install_total{result}：安装和升级都算，result 是 success 或者错误码。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

from prometheus_client import CollectorRegistry, Counter

from app.core.audit import AuditEvent, AuditOutcome, record_rejection
from app.core.errors import AppError
from app.core.telemetry import TelemetryManager
from app.toolhub.admin.context import AdminContext
from app.toolhub.admin.tools_service import AUDITED_FAILURES
from app.toolhub.package_tables import ToolPackageVersionTable

__all__ = [
    "ACTIVATE_ACTION",
    "INSTALL_ACTION",
    "UPGRADE_ACTION",
    "installs_counted",
    "package_audited",
    "version_facts",
]

INSTALL_ACTION = "toolhub.package.install"
UPGRADE_ACTION = "toolhub.package.upgrade"
ACTIVATE_ACTION = "toolhub.package.activate"
_BAD_PACKAGE_CODES = frozenset(
    {"PACKAGE_VERIFICATION_FAILED", "PACKAGE_INVALID", "PACKAGE_MANIFEST_MISMATCH"}
)
_SUCCESS = "success"
_CRASHED = "error"
_COUNTERS: dict[int, tuple[CollectorRegistry, Counter]] = {}


def version_facts(row: ToolPackageVersionTable) -> dict[str, Any]:
    """审计摘要里标识一个版本的几项。"""
    return {
        "package_id": row.package_id,
        "version": row.version,
        "risk": row.risk,
        "sha256": row.sha256,
    }


@asynccontextmanager
async def package_audited(ctx: AdminContext, event: AuditEvent) -> AsyncIterator[None]:
    """失败审计都在独立事务里写，请求随后回滚也不丢。"""
    try:
        yield
    except AppError as exc:
        if exc.code in _BAD_PACKAGE_CODES:
            failed = replace(event, outcome=AuditOutcome.FAILURE, error_code=exc.code)
            await ctx.audit.record_detached(failed)
        elif exc.status_code in AUDITED_FAILURES:
            await record_rejection(ctx.audit, event, error_code=exc.code)
        raise


def _counter(ctx: AdminContext) -> Counter | None:
    """同一个注册表只登记一次（写法同 sync.sync_metrics）；没装配遥测时不计。"""
    telemetry = getattr(ctx.request.app.state, "telemetry", None)
    if not isinstance(telemetry, TelemetryManager):
        return None
    registry = telemetry.registry
    cached = _COUNTERS.get(id(registry))
    if cached is not None and cached[0] is registry:
        return cached[1]
    counter = Counter(
        "ap_toolhub_package_install_total", "安装、升级包的次数", ["result"], registry=registry
    )
    _COUNTERS[id(registry)] = (registry, counter)
    return counter


@asynccontextmanager
async def installs_counted(ctx: AdminContext) -> AsyncIterator[None]:
    result = _CRASHED
    try:
        yield
        result = _SUCCESS
    except AppError as exc:
        result = exc.code
        raise
    finally:
        counter = _counter(ctx)
        if counter is not None:
            counter.labels(result=result).inc()
