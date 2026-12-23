"""清理（5.6）：启动时按标签全删、每分钟清扫、只认自己的标签。"""

from __future__ import annotations

import logging

import pytest

from app.sandbox.driver import ContainerSummary, DriverError, managed_labels
from app.sandbox.fake import FakeDriver
from app.sandbox.pool import PoolManager, Sandbox, SandboxState
from app.sandbox.reaper import (
    IDLE_MAX_S,
    TAKEN_GRACE_S,
    UNKNOWN_GRACE_S,
    Reaper,
    plan_sweep,
    remove_all_managed,
)
from app.sandbox.spec import PoolKey
from tests.support import make_settings

KEY = PoolKey("sha256:img", "runc", False, 256)
NOW = 5000.0
WALL = 1_700_000_000.0
MINE = managed_labels({"agentplatform.test": "unit"})


def _sandbox(container_id: str, state: SandboxState, **fields: float) -> Sandbox:
    sandbox = Sandbox(id=container_id, key=KEY, created_at=0.0, **fields)
    sandbox.state = state
    return sandbox


def _summary(container_id: str, state: str = "running", age_s: float = 0.0) -> ContainerSummary:
    return ContainerSummary(id=container_id, labels=MINE, state=state, created_at=WALL - age_s)


def test_plan_sweep_picks_stale_vanished_and_old_unknown() -> None:
    known = [
        _sandbox("idle-ok", SandboxState.IDLE, idle_since=NOW - 10),
        _sandbox("idle-old", SandboxState.IDLE, idle_since=NOW - IDLE_MAX_S - 1),
        _sandbox("idle-exited", SandboxState.IDLE, idle_since=NOW - 10),
        _sandbox("idle-gone", SandboxState.IDLE, idle_since=NOW - 10),
        _sandbox("taken-ok", SandboxState.RUNNING, expires_at=NOW - TAKEN_GRACE_S + 1),
        _sandbox("taken-late", SandboxState.RUNNING, expires_at=NOW - TAKEN_GRACE_S - 1),
        _sandbox("taken-gone", SandboxState.TAKEN, expires_at=NOW + 100),
    ]
    containers = [
        _summary("idle-ok"),
        _summary("idle-old"),
        _summary("idle-exited", state="exited"),
        _summary("taken-ok"),
        _summary("taken-late"),
        _summary("stranger-young", age_s=UNKNOWN_GRACE_S - 1),
        _summary("stranger-old", age_s=UNKNOWN_GRACE_S + 1),
    ]
    plan = plan_sweep(containers, known, now=NOW, wall=WALL)
    assert sorted(item.id for item in plan.stale) == ["idle-exited", "idle-old", "taken-late"]
    assert [item.id for item in plan.vanished] == ["idle-gone"]  # 取出的由执行流程收尾
    assert plan.unknown == ["stranger-old"]


def test_sandbox_already_being_removed_is_left_alone() -> None:
    sandbox = _sandbox("x", SandboxState.IDLE, idle_since=NOW - IDLE_MAX_S - 1)
    sandbox.removing = True
    plan = plan_sweep([_summary("x")], [sandbox], now=NOW, wall=WALL)
    assert plan.stale == []


async def _started(driver: FakeDriver, labels: dict[str, str]) -> str:
    container_id = await driver.create({"Labels": labels})
    await driver.start(container_id)
    return container_id


async def test_startup_cleanup_only_touches_containers_with_our_labels() -> None:
    driver = FakeDriver()
    mine = await _started(driver, {**MINE, "agentplatform.pool": "runc/256"})
    other_test = await _started(driver, managed_labels({"agentplatform.test": "x2"}))
    unmanaged = await _started(driver, {"agentplatform.test": "unit"})
    assert await remove_all_managed(driver, MINE) == 1
    assert mine not in driver.containers
    assert {other_test, unmanaged} <= set(driver.containers)


async def test_remove_failures_are_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    driver = FakeDriver()
    await _started(driver, MINE)
    driver.fail["remove"] = DriverError("remove", "boom")
    assert await remove_all_managed(driver, MINE) == 0
    assert "强删沙箱容器失败" in caplog.text


async def test_sweep_removes_exited_idle_and_unknown_containers() -> None:
    wall = [WALL]
    driver = FakeDriver(wall=lambda: wall[0])
    settings = make_settings(memory_tiers_mb=(256,), extra_labels=("agentplatform.test=unit",))
    pools = PoolManager(
        driver, settings=settings, image="sha256:img", egress_enabled=False, create_rate=1e6
    )
    pools.fill()
    await pools.settle()
    assert pools.idle_counts() == {"runc/256": 2}
    exited = pools.live()[0].id
    driver.exit_container(exited)
    stranger = await _started(driver, MINE)
    wall[0] += UNKNOWN_GRACE_S + 1
    plan = await Reaper(driver, pools, wall=lambda: wall[0]).sweep()
    assert [item.id for item in plan.stale] == [exited]
    assert plan.unknown == [stranger]
    await pools.settle()
    assert exited not in driver.containers
    assert pools.idle_counts() == {"runc/256": 1}
    assert stranger not in driver.containers
    pools.fill()
    await pools.settle()
    assert pools.idle_counts() == {"runc/256": 2}
    await pools.close()


async def test_sweep_forgets_idle_containers_removed_behind_our_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="app")
    driver = FakeDriver()
    settings = make_settings(memory_tiers_mb=(256,), warm_pool_size=1)
    pools = PoolManager(
        driver, settings=settings, image="sha256:img", egress_enabled=False, create_rate=1e6
    )
    pools.fill()
    await pools.settle()
    assert pools.idle_counts() == {"runc/256": 1}
    gone = pools.live()[0]
    driver.containers.pop(gone.id)  # 有人在外面 docker rm 了
    plan = await Reaper(driver, pools).sweep()
    assert plan.vanished == [gone]
    assert gone.state == SandboxState.REMOVED
    assert pools.idle_counts() == {"runc/256": 0}
    assert "清扫" in caplog.text
    await pools.close()
