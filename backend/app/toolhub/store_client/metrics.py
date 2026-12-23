"""仓库同步的指标（docs/design/store-v1.md 6.2、6.4、6.5）。

同步在 worker 里跑，worker 没有指标出口（toolhub-v1.md 16.3），所以由 api 在抓取时从库里读。每个 api
副本给出的值都一样，聚合时取 max，不要相加。

- ap_toolhub_store_stale 按现在的时间算，不看 stale_since：worker 整个停掉时没人写状态，也报得出来；
- ap_toolhub_store_last_success_at、ap_toolhub_store_metadata_expires_at 是 Unix 时间，没同步成功过
  时不出现；
- ap_toolhub_package_revoked_total 数的是审计里的 toolhub.package.revoked：卸载以后也不会变少。
"""

from __future__ import annotations

import weakref
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from prometheus_client.registry import Collector
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.core.telemetry import TelemetryManager
from app.core.utils import utcnow
from app.toolhub.repo.store import get_sync_state
from app.toolhub.store_client.state import REVOKED_ACTION, is_stale

__all__ = ["StoreMetrics", "install_store_metrics"]


@dataclass(frozen=True, slots=True)
class _Values:
    stale: bool = False
    consecutive_failures: int = 0
    last_success_at: datetime | None = None
    expires_at: datetime | None = None
    revoked: int = 0


def _gauge(name: str, text: str, value: float | None) -> GaugeMetricFamily:
    """value 为空时只有说明、没有值。"""
    return GaugeMetricFamily(f"ap_toolhub_store_{name}", text, value=value)


class StoreMetrics(Collector):
    def __init__(
        self, settings: Settings, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        self._values = _Values()
        self.connect(settings, session_factory)

    def connect(
        self, settings: Settings, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory

    async def refresh(self) -> None:
        async with self._session_factory() as session:
            state = await get_sync_state(session)
            counted = select(func.count()).where(AuditLogTable.action == REVOKED_ACTION)
            revoked = int((await session.execute(counted)).scalar_one())
        if state is None:
            self._values = _Values(revoked=revoked)
            return
        self._values = _Values(
            stale=is_stale(state, self._settings, utcnow()),
            consecutive_failures=state.consecutive_failures,
            last_success_at=state.last_success_at,
            expires_at=state.expires_at,
            revoked=revoked,
        )

    def collect(self) -> Iterator[GaugeMetricFamily | CounterMetricFamily]:
        values = self._values
        succeeded = values.last_success_at.timestamp() if values.last_success_at else None
        expires = values.expires_at.timestamp() if values.expires_at else None
        yield _gauge("stale", "太久没同步成功时为 1", float(values.stale))
        yield _gauge(
            "consecutive_failures", "连续同步失败的次数", float(values.consecutive_failures)
        )
        yield _gauge("last_success_at", "最近一次同步成功的时间", succeeded)
        yield _gauge("metadata_expires_at", "信任的签名元数据最早的过期时间", expires)
        yield CounterMetricFamily(
            "ap_toolhub_package_revoked", "被吊销的已安装版本数", value=float(values.revoked)
        )


_INSTALLED: weakref.WeakKeyDictionary[TelemetryManager, StoreMetrics] = weakref.WeakKeyDictionary()


def install_store_metrics(
    telemetry: TelemetryManager,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """启用了仓库的 api 启动时调。同名的指标只能注册一次，同一个应用再次启动时只换数据库。"""
    installed = _INSTALLED.get(telemetry)
    if installed is not None:
        installed.connect(settings, session_factory)
        return
    metrics = _INSTALLED[telemetry] = StoreMetrics(settings, session_factory)
    telemetry.registry.register(metrics)
    telemetry.refresh_on_scrape(metrics.refresh)
