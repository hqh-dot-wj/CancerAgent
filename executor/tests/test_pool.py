"""预热池（5.5）：原子出池、一次性、补充、空闲回收、跟镜像、关闭时全删。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest

from app.sandbox.driver import POOL_LABEL, DriverError
from app.sandbox.fake import FakeDriver
from app.sandbox.pool import IDLE_RECYCLE_SECONDS, PoolManager, Sandbox, SandboxState
from app.sandbox.spec import PoolKey
from tests.support import make_settings

IMAGE = "sha256:image-a"


class FakeClock:
    def __init__(self) -> None:
        self.value = 1000.0

    def __call__(self) -> float:
        return self.value


def _pools(driver: FakeDriver, clock: FakeClock, **overrides: object) -> PoolManager:
    egress = bool(overrides.pop("egress", False))
    return PoolManager(
        driver,
        settings=make_settings(**overrides),
        image=IMAGE,
        egress_enabled=egress,
        now=clock,
        create_rate=1e6,
    )


@pytest.fixture
def driver() -> FakeDriver:
    return FakeDriver()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
async def pools(driver: FakeDriver, clock: FakeClock) -> AsyncIterator[PoolManager]:
    manager = _pools(driver, clock, memory_tiers_mb=(256,))
    yield manager
    await manager.close()


def _idle(pools: PoolManager, name: str = "runc/256") -> int:
    return pools.idle_counts().get(name, 0)


async def test_fill_prewarms_every_tier_but_not_egress_pools(
    driver: FakeDriver, clock: FakeClock
) -> None:
    manager = _pools(driver, clock)
    manager.fill()
    await manager.settle()
    assert manager.idle_counts() == {"runc/256": 2, "runc/512": 2}
    assert len(driver.created) == 4
    assert all(item.state == "running" for item in driver.containers.values())
    pools_seen = {json.dumps(config["Labels"], sort_keys=True) for config in driver.created}
    assert len(pools_seen) == 2
    await manager.close()
    assert driver.containers == {}


async def test_egress_pools_are_prewarmed_only_when_egress_is_available(
    driver: FakeDriver, clock: FakeClock
) -> None:
    manager = _pools(driver, clock, memory_tiers_mb=(256,), egress=True)
    manager.fill()
    await manager.settle()
    assert manager.idle_counts() == {"runc/256": 2, "runc-egress/256": 2}
    egress_configs = [c for c in driver.created if c["Labels"][POOL_LABEL] == "runc-egress/256"]
    assert len(egress_configs) == 2
    assert all("Binds" in config["HostConfig"] for config in egress_configs)
    await manager.close()


async def test_idle_containers_carry_no_tenant_data(pools: PoolManager, driver: FakeDriver) -> None:
    pools.fill()
    await pools.settle()
    assert _idle(pools) == 2
    first, second = driver.created
    assert first == second  # 同一个池的创建参数一模一样：谁取走都一样


async def test_take_is_atomic_and_taken_containers_never_return(
    pools: PoolManager, driver: FakeDriver
) -> None:
    pools.fill()
    await pools.settle()
    assert _idle(pools) == 2
    warm_ids = {sandbox.id for sandbox in pools.live()}
    key = pools.key_for(egress=False, tier_mb=256)
    acquired = await asyncio.gather(*(pools.acquire(key) for _ in range(3)))
    ids = [item.sandbox.id for item in acquired]
    assert len(set(ids)) == 3
    assert sum(item.cold for item in acquired) == 1
    assert {item.sandbox.id for item in acquired if not item.cold} == warm_ids
    stats = pools.take_stats()
    assert (stats.hits, stats.cold_starts) == (2, 1)
    await pools.settle()
    assert _idle(pools) == 2
    idle_ids = {s.id for s in pools.live() if s.state == SandboxState.IDLE}
    assert idle_ids.isdisjoint(ids)
    state = await pools.finish(acquired[0].sandbox)
    assert state is not None
    assert acquired[0].sandbox.state == SandboxState.REMOVED
    assert ids[0] not in driver.containers
    assert _idle(pools) == 2


async def test_idle_container_past_recycle_age_is_skipped_on_take(
    pools: PoolManager, driver: FakeDriver, clock: FakeClock
) -> None:
    pools.fill()
    await pools.settle()
    assert _idle(pools) == 2
    old_ids = {sandbox.id for sandbox in pools.live()}
    clock.value += IDLE_RECYCLE_SECONDS
    acquired = await pools.acquire(pools.key_for(egress=False, tier_mb=256))
    assert acquired.cold is True
    assert acquired.sandbox.id not in old_ids
    await pools.settle()
    assert old_ids.isdisjoint(driver.containers)


async def test_recycle_expired_replaces_old_idle_containers(
    pools: PoolManager, driver: FakeDriver, clock: FakeClock
) -> None:
    pools.fill()
    await pools.settle()
    assert _idle(pools) == 2
    old_ids = {sandbox.id for sandbox in pools.live()}
    clock.value += IDLE_RECYCLE_SECONDS
    assert pools.recycle_expired() == 2
    await pools.settle()
    assert old_ids.isdisjoint(driver.containers) and _idle(pools) == 2


async def test_retarget_recycles_the_old_image(pools: PoolManager, driver: FakeDriver) -> None:
    pools.fill()
    await pools.settle()
    assert _idle(pools) == 2
    old_ids = {sandbox.id for sandbox in pools.live()}
    pools.retarget("sha256:image-b")
    await pools.settle()
    assert old_ids.isdisjoint(driver.containers) and _idle(pools) == 2
    assert pools.key_for(egress=False, tier_mb=256).image == "sha256:image-b"
    assert {c.config["Image"] for c in driver.containers.values()} == {"sha256:image-b"}


async def test_refill_failure_is_counted_and_the_next_fill_retries(
    pools: PoolManager, driver: FakeDriver
) -> None:
    driver.fail["create"] = DriverError("create", "boom")
    pools.fill()
    await pools.settle()
    assert pools.stats.create_failures >= 1
    assert _idle(pools) == 0
    del driver.fail["create"]
    pools.fill()
    await pools.settle()
    assert _idle(pools) == 2


async def test_start_failure_removes_the_created_container(
    pools: PoolManager, driver: FakeDriver
) -> None:
    driver.fail["start"] = DriverError("start", "boom")
    with pytest.raises(DriverError):
        await pools.acquire(pools.key_for(egress=False, tier_mb=256))
    await pools.settle()
    assert driver.containers == {} and driver.calls["create"] >= 1
    del driver.fail["start"]


async def test_finish_reads_exit_code_before_removing(driver: FakeDriver, clock: FakeClock) -> None:
    manager = _pools(driver, clock, memory_tiers_mb=(256,), warm_pool_size=0)
    acquired = await manager.acquire(manager.key_for(egress=False, tier_mb=256))
    driver.exit_container(acquired.sandbox.id, 3)
    state = await manager.finish(acquired.sandbox)
    assert state is not None
    assert (state.running, state.exit_code, state.oom_killed) == (False, 3, False)
    assert driver.containers == {}
    assert manager.live() == []
    await manager.close()


async def test_remove_failure_leaves_container_for_the_sweeper(
    driver: FakeDriver, clock: FakeClock
) -> None:
    manager = _pools(driver, clock, memory_tiers_mb=(256,), warm_pool_size=0)
    acquired = await manager.acquire(manager.key_for(egress=False, tier_mb=256))
    driver.fail["remove"] = DriverError("remove", "boom")
    await manager.finish(acquired.sandbox)
    assert acquired.sandbox.id in driver.containers  # Docker 里还在
    assert manager.live() == []  # 登记里没有了：清扫按「不认识的容器」删
    del driver.fail["remove"]
    await manager.close()


async def test_close_removes_everything_and_stops_refilling(
    pools: PoolManager, driver: FakeDriver
) -> None:
    pools.fill()
    await pools.settle()
    assert _idle(pools) == 2
    await pools.acquire(pools.key_for(egress=False, tier_mb=256))
    await pools.close()
    assert driver.containers == {}
    pools.fill()
    await asyncio.sleep(0.01)
    assert driver.containers == {}


async def test_warm_pool_size_zero_only_cold_starts(driver: FakeDriver, clock: FakeClock) -> None:
    manager = _pools(driver, clock, memory_tiers_mb=(256,), warm_pool_size=0)
    manager.fill()
    await asyncio.sleep(0.01)
    assert driver.created == []
    acquired = await manager.acquire(manager.key_for(egress=False, tier_mb=256))
    assert acquired.cold is True
    await manager.close()


def test_sandbox_state_only_moves_forward() -> None:
    sandbox = Sandbox(id="c", key=PoolKey("i", "runc", False, 256), created_at=0.0)
    assert sandbox.advance(SandboxState.IDLE) is True
    assert sandbox.advance(SandboxState.CREATED) is False
    assert sandbox.advance(SandboxState.IDLE) is False
    assert sandbox.advance(SandboxState.FINISHED) is True
    assert sandbox.advance(SandboxState.TAKEN) is False
    assert sandbox.state == SandboxState.FINISHED
