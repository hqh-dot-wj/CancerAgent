"""同步状态的判断和指标（docs/design/store-v1.md 6.2、6.4），以及它们在 core 里用到的几样。"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core import telemetry as telemetry_module
from app.core.config import Settings
from app.core.locking import DistributedLockManager
from app.core.telemetry import TelemetryManager
from app.core.worker_runtime import CeleryTaskQueue
from app.toolhub.admin.store_service import SYNC_TASK
from app.toolhub.admin.store_views import sync_health
from app.toolhub.schemas.store import StoreSyncHealth
from app.toolhub.store_client.metrics import install_store_metrics
from app.toolhub.store_client.state import is_stale
from app.toolhub.store_tables import StoreSyncStateTable
from tests.conftest import FakeAsyncRedis
from worker.celery_app import create_celery_app

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


def _state(**columns: Any) -> StoreSyncStateTable:
    values = {
        "last_attempt_at": NOW,
        "last_success_at": NOW,
        "expires_at": NOW + HOUR,
        "consecutive_failures": 0,
    }
    return StoreSyncStateTable(**(values | columns))


# ---------------------------------------------------------------- 健康状态


@pytest.mark.parametrize(
    ("state", "health"),
    [
        (None, StoreSyncHealth.NEVER),
        (_state(last_success_at=None, expires_at=None), StoreSyncHealth.NEVER),
        # 刚执行过 store reset-trust
        (_state(expires_at=None), StoreSyncHealth.NEVER),
        (_state(), StoreSyncHealth.OK),
        (_state(last_error_code="STORE_UNREACHABLE"), StoreSyncHealth.FAILED),
        (_state(expires_at=NOW), StoreSyncHealth.EXPIRED),
        (_state(expires_at=NOW, last_error_code="STORE_UNREACHABLE"), StoreSyncHealth.EXPIRED),
    ],
    ids=["no-row", "never", "reset", "ok", "failed", "expired", "expired-and-failed"],
)
def test_health(state: StoreSyncStateTable | None, health: StoreSyncHealth) -> None:
    """过期比失败要紧：过期以后不能安装，失败时目录还能用。"""
    assert sync_health(state, NOW) == health


@pytest.mark.parametrize(
    ("columns", "stale"),
    [
        ({"last_success_at": NOW - 24 * HOUR}, True),
        ({"last_success_at": NOW - 23 * HOUR}, False),
        # 一直失败，但最近成功过
        ({"last_success_at": NOW - HOUR, "consecutive_failures": 500}, False),
        ({"last_success_at": None, "consecutive_failures": 143}, False),
        ({"last_success_at": None, "consecutive_failures": 144}, True),
    ],
)
def test_stale_after_the_configured_hours(
    test_settings: Settings, columns: dict[str, Any], stale: bool
) -> None:
    """默认 24 小时。从没成功过的，按失败次数乘 10 分钟的周期估。"""
    assert is_stale(_state(**columns), test_settings, NOW) is stale


# ---------------------------------------------------------------- 指标


class _Rows:
    """一次只读的会话：给出状态行和被吊销的版本数；failing 时像数据库连不上。"""

    def __init__(self, state: StoreSyncStateTable | None, revoked: int = 0) -> None:
        self.state, self.revoked, self.failing = state, revoked, False

    def __call__(self) -> _Rows:
        return self

    async def __aenter__(self) -> _Rows:
        if self.failing:
            raise ConnectionError("数据库连不上")
        return self

    async def __aexit__(self, *_: object) -> None: ...

    async def get(self, _table: object, _key: object) -> StoreSyncStateTable | None:
        return self.state

    async def execute(self, _stmt: object) -> SimpleNamespace:
        return SimpleNamespace(scalar_one=lambda: self.revoked)


async def _scraped(telemetry: TelemetryManager) -> dict[str, float]:
    body, _ = await telemetry.scrape()
    lines = [line for line in body.decode().splitlines() if not line.startswith("#")]
    pairs = (line.rsplit(" ", 1) for line in lines)
    return {
        name: float(value)
        for name, value in pairs
        if name.startswith(("ap_toolhub_store_", "ap_toolhub_package_"))
    }


async def test_metrics_are_read_when_scraped(test_settings: Settings) -> None:
    """worker 写库，api 抓取时现读；过没过期、停没停按抓取的时间算，worker 停了也报得出来。"""
    telemetry = TelemetryManager(test_settings)
    success = datetime.now(tz=UTC) - 30 * HOUR
    rows = _Rows(_state(last_success_at=success, consecutive_failures=2), revoked=3)
    install_store_metrics(telemetry, test_settings, rows)
    assert await _scraped(telemetry) == {
        "ap_toolhub_store_stale": 1,
        "ap_toolhub_store_consecutive_failures": 2,
        "ap_toolhub_store_last_success_at": pytest.approx(success.timestamp()),
        "ap_toolhub_store_metadata_expires_at": (NOW + HOUR).timestamp(),
        "ap_toolhub_package_revoked_total": 3,
    }


async def test_times_are_absent_before_the_first_success(test_settings: Settings) -> None:
    telemetry = TelemetryManager(test_settings)
    install_store_metrics(telemetry, test_settings, _Rows(None))
    assert await _scraped(telemetry) == {
        "ap_toolhub_store_stale": 0,
        "ap_toolhub_store_consecutive_failures": 0,
        "ap_toolhub_package_revoked_total": 0,
    }


async def test_restarted_app_reads_from_the_new_database(test_settings: Settings) -> None:
    """同一个应用再次启动：不重复注册，也不接着用已经关掉的数据库。"""
    telemetry = TelemetryManager(test_settings)
    closed = _Rows(None)
    install_store_metrics(telemetry, test_settings, closed)
    closed.failing = True
    install_store_metrics(telemetry, test_settings, _Rows(None, revoked=5))
    assert (await _scraped(telemetry))["ap_toolhub_package_revoked_total"] == 5


async def test_scrape_survives_a_broken_database(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """读不到时沿用上一次的值，卡住时不等太久，别的指标照常导出。"""
    telemetry = TelemetryManager(test_settings)
    rows = _Rows(None, revoked=5)
    install_store_metrics(telemetry, test_settings, rows)
    await telemetry.scrape()
    rows.failing = True

    async def stuck() -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(telemetry_module, "SCRAPE_REFRESH_SECONDS", 0.05)
    telemetry.refresh_on_scrape(stuck)
    telemetry.http_requests_total.labels("GET", "/x", "200").inc()
    assert (await _scraped(telemetry))["ap_toolhub_package_revoked_total"] == 5
    assert b'path="/x"' in (await telemetry.scrape())[0]


# ---------------------------------------------------------------- 锁和投递


async def test_lock_can_be_looked_at_without_taking_it(fake_redis: FakeAsyncRedis) -> None:
    locks = DistributedLockManager(fake_redis)
    assert await locks.is_held("toolhub:store:sync") is False
    async with locks.acquire("toolhub:store:sync"):
        assert await locks.is_held("toolhub:store:sync") is True
        assert await locks.is_held("other") is False
    assert await locks.is_held("toolhub:store:sync") is False


class _Celery:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []

    def send_task(self, name: str, **options: Any) -> None:
        self.sent.append((name, options))


@pytest.mark.parametrize(
    ("send", "options"),
    [
        (
            lambda queue: queue.send("t", kwargs={"force": True}),
            {"args": [], "kwargs": {"force": True}, "countdown": None},
        ),
        (
            lambda queue: queue.send("t", ("a", 1), countdown=2.0),
            {"args": ["a", 1], "kwargs": {}, "countdown": 2.0},
        ),
    ],
    ids=["keyword", "positional"],
)
async def test_queue_passes_keyword_arguments(
    send: Callable[[CeleryTaskQueue], Any], options: dict[str, Any]
) -> None:
    celery = _Celery()
    assert await send(CeleryTaskQueue(celery)) is True
    assert celery.sent == [("t", options)]


def test_sync_now_names_a_registered_task() -> None:
    """后台按名字投递：和 worker 里登记的对不上时，任务在队列里报错，页面上看不出来。"""
    celery = create_celery_app(broker_url="redis://localhost:6379/1")
    celery.loader.import_default_modules()
    bound = inspect.signature(celery.tasks[SYNC_TASK].run).bind(force=True)
    assert bound.kwargs == {"force": True}
