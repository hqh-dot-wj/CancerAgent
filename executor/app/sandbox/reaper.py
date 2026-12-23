"""清理（docs/design/executor-v1.md 5.6）。

四层：
1. 所有容器都带 agentplatform.managed=1（spec.py）；
2. 启动时按标签强删全部（remove_all_managed；systemd 的 ExecStartPre 也做一次）；
3. 每分钟清扫一次（Reaper.sweep）：
   - 取出后超过「这次执行的截止时间加 30 秒」的；
   - 空闲超过 15 分钟的，以及 Docker 里已经不在跑的空闲容器；
   - 不在登记里、建了超过一分钟的（比如创建请求超时了，Docker 那边却建成了）；
4. 容器自带寿命：运行器等请求有超时，执行有截止时间。
宿主不碰沙箱写过的东西：清理只按容器 ID 调 Docker API，不读写 /workspace，不跟随符号链接。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from app.sandbox.driver import ContainerSummary, DriverError, SandboxDriver
from app.sandbox.pool import PoolManager, Sandbox, SandboxState

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_S = 60.0
TAKEN_GRACE_S = 30.0  # 取出后超过截止时间这么久还没删的，强删
IDLE_MAX_S = 15 * 60.0
UNKNOWN_GRACE_S = 60.0  # 不在登记里的容器，建了这么久还在就删
REMOVE_CONCURRENCY = 8
RUNNING = "running"

Clock = Callable[[], float]


async def remove_containers(driver: SandboxDriver, container_ids: Sequence[str]) -> int:
    """按 ID 强删，最多 REMOVE_CONCURRENCY 个同时删。返回删掉的个数，失败的只记日志。"""
    gate = asyncio.Semaphore(REMOVE_CONCURRENCY)

    async def remove_one(container_id: str) -> bool:
        async with gate:
            try:
                await driver.remove(container_id)
            except DriverError as exc:
                logger.warning("强删沙箱容器失败：%s", exc)
                return False
        return True

    results = await asyncio.gather(*(remove_one(container_id) for container_id in container_ids))
    return sum(results)


async def remove_all_managed(driver: SandboxDriver, labels: Mapping[str, str]) -> int:
    """启动时：按标签强删全部容器，包括上一个进程被强杀时留下的。"""
    containers = await driver.list(labels)
    removed = await remove_containers(driver, [item.id for item in containers])
    if containers:
        logger.info("启动清理：找到 %d 个残留的沙箱容器，删掉 %d 个", len(containers), removed)
    return removed


@dataclass(frozen=True, slots=True)
class SweepPlan:
    stale: list[Sandbox]  # 登记着、该删的
    vanished: list[Sandbox]  # 登记着、Docker 里已经没有的
    unknown: list[str]  # 不在登记里的容器 ID


def _is_stale(sandbox: Sandbox, docker_state: str, now: float) -> bool:
    if sandbox.removing:
        return False
    if sandbox.state == SandboxState.IDLE:
        return docker_state != RUNNING or now - sandbox.idle_since > IDLE_MAX_S
    if sandbox.state in (SandboxState.TAKEN, SandboxState.RUNNING):
        return sandbox.expires_at > 0 and now > sandbox.expires_at + TAKEN_GRACE_S
    return False


def plan_sweep(
    containers: Sequence[ContainerSummary],
    known: Sequence[Sandbox],
    *,
    now: float,
    wall: float,
) -> SweepPlan:
    """纯函数：比对 Docker 里的容器和登记，挑出该删的。"""
    registry = {sandbox.id: sandbox for sandbox in known}
    listed = {item.id for item in containers}
    stale: list[Sandbox] = []
    unknown: list[str] = []
    for item in containers:
        sandbox = registry.get(item.id)
        if sandbox is None:
            if wall - item.created_at > UNKNOWN_GRACE_S:
                unknown.append(item.id)
        elif _is_stale(sandbox, item.state, now):
            stale.append(sandbox)
    vanished = [
        sandbox
        for sandbox in known
        if sandbox.id not in listed and sandbox.state == SandboxState.IDLE
    ]
    return SweepPlan(stale=stale, vanished=vanished, unknown=unknown)


class Reaper:
    """每分钟清扫一次。删除登记着的容器交给池在后台做，不认识的在这里直接删。"""

    def __init__(
        self,
        driver: SandboxDriver,
        pools: PoolManager,
        *,
        now: Clock = time.monotonic,
        wall: Clock = time.time,
    ) -> None:
        self._driver = driver
        self._pools = pools
        self._now = now
        self._wall = wall

    async def sweep(self) -> SweepPlan:
        containers = await self._driver.list(self._pools.labels)
        plan = plan_sweep(containers, self._pools.live(), now=self._now(), wall=self._wall())
        for sandbox in plan.stale:
            self._pools.discard(sandbox)
        for sandbox in plan.vanished:
            self._pools.forget(sandbox)
        await remove_containers(self._driver, plan.unknown)
        if plan.stale or plan.vanished or plan.unknown:
            logger.info(
                "清扫：强删 %d 个超时或失效的容器，%d 个已经不在，%d 个不在登记里",
                len(plan.stale),
                len(plan.vanished),
                len(plan.unknown),
            )
        return plan
