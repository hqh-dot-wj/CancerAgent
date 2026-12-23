"""预热池（docs/design/executor-v1.md 5.5）。

- 池键是镜像、运行时、网络方式、资源档；每个池保持 WARM_POOL_SIZE 个空闲容器，池空了同步冷启动。
- 一次性：出池是原子的（取出之间没有 await），取走的容器不会回到池里；
  容器状态只往前走：创建、空闲、取出、运行、结束或被杀、已删除。
- 空闲容器里没有任何代码、密钥和令牌：创建参数里本来就没有租户数据（spec.py）。
- 运行器空等 10 分钟会自己退出，池在这之前一分钟把它换掉；取出时也跳过空闲太久的。
- 补充在后台做，和冷启动共用一个创建速率上限。
- 镜像变了（开发机重建了标签），旧池整个回收，按新镜像补。
"""

from __future__ import annotations

import asyncio
import enum
import logging
import time
from collections import Counter, deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from app.config import ExecutorSettings
from app.sandbox.driver import ContainerState, DriverError, SandboxDriver, managed_labels
from app.sandbox.spec import PoolKey, container_config, runtime_for
from runner.protocol import REQUEST_WAIT_SECONDS

logger = logging.getLogger(__name__)

IDLE_RECYCLE_SECONDS = REQUEST_WAIT_SECONDS - 60  # 运行器空等 10 分钟自己退出，提前一分钟换掉
CREATE_RATE_PER_SECOND = 10.0
SHUTDOWN_TIMEOUT_S = 30.0

Clock = Callable[[], float]


class SandboxState(enum.IntEnum):
    CREATED = 1
    IDLE = 2
    TAKEN = 3
    RUNNING = 4
    FINISHED = 5  # 正常结束或被杀
    REMOVED = 6


@dataclass(slots=True, eq=False)
class Sandbox:
    """一个沙箱容器。执行 ID 不在这里，只在执行流程的内存和日志里。"""

    id: str
    key: PoolKey
    created_at: float
    state: SandboxState = SandboxState.CREATED
    idle_since: float = 0.0
    taken_at: float = 0.0
    expires_at: float = 0.0  # 取出后：这次执行的截止时间加上 KILL_GRACE，清扫按它判定
    removing: bool = False

    def advance(self, state: SandboxState) -> bool:
        """只往前走；往回走或原地不动时返回 False，状态不变。"""
        if state <= self.state:
            return False
        self.state = state
        return True


@dataclass(frozen=True, slots=True)
class Acquired:
    sandbox: Sandbox
    cold: bool


@dataclass(slots=True)
class PoolStats:
    """每分钟汇总一次后清零。"""

    hits: int = 0
    cold_starts: int = 0
    create_failures: int = 0


class RateLimiter:
    """创建速率上限：按到达顺序排时隙，冷启动和补充共用。

    用真实的单调时钟：它决定要睡多久，不能跟着池的时钟（测试里池的时钟是拨动的假时钟）。
    """

    def __init__(self, per_second: float) -> None:
        self._interval = 1.0 / per_second
        self._next = 0.0

    async def wait(self) -> None:
        now = time.monotonic()
        slot = max(now, self._next)
        self._next = slot + self._interval
        if slot > now:
            await asyncio.sleep(slot - now)


def _log_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.error("沙箱后台任务异常", exc_info=task.exception())


class PoolManager:
    """按池键管空闲容器，也记着所有还没删的容器，给清扫用。"""

    def __init__(
        self,
        driver: SandboxDriver,
        *,
        settings: ExecutorSettings,
        image: str,
        egress_enabled: bool,
        now: Clock = time.monotonic,
        create_rate: float = CREATE_RATE_PER_SECOND,
    ) -> None:
        self._driver = driver
        self._settings = settings
        self._image = image
        self._egress_enabled = egress_enabled
        self._now = now
        self._limiter = RateLimiter(create_rate)
        self._labels = managed_labels(settings.extra_label_map)
        self._idle: dict[PoolKey, deque[Sandbox]] = {}
        self._live: dict[str, Sandbox] = {}
        self._pending: Counter[PoolKey] = Counter()
        self._refills: dict[PoolKey, asyncio.Task[None]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._closing = False
        self.stats = PoolStats()

    # ------------------------------------------------------------ 池键与状态

    @property
    def labels(self) -> dict[str, str]:
        return dict(self._labels)

    @property
    def image(self) -> str:
        return self._image

    def key_for(self, *, egress: bool, tier_mb: int) -> PoolKey:
        runtime = runtime_for(self._settings.sandbox_runtime, egress=egress)
        return PoolKey(image=self._image, runtime=runtime, egress=egress, tier_mb=tier_mb)

    def warm_keys(self) -> list[PoolKey]:
        """要预热的池。出网在 M3.2 才可用，之前不预热出网池。"""
        modes = (False, True) if self._egress_enabled else (False,)
        tiers = self._settings.memory_tiers_mb
        return [self.key_for(egress=egress, tier_mb=tier) for egress in modes for tier in tiers]

    def idle_counts(self) -> dict[str, int]:
        return {key.name: len(self._idle.get(key, ())) for key in self.warm_keys()}

    def live(self) -> list[Sandbox]:
        return list(self._live.values())

    def take_stats(self) -> PoolStats:
        stats, self.stats = self.stats, PoolStats()
        return stats

    # ------------------------------------------------------------ 取出

    def take(self, key: PoolKey) -> Sandbox | None:
        """原子地取一个空闲容器：从检查到取走之间没有 await。空闲太久的顺手换掉。"""
        idle = self._idle.get(key)
        now = self._now()
        while idle:
            sandbox = idle.popleft()
            if now - sandbox.idle_since < IDLE_RECYCLE_SECONDS and sandbox.advance(
                SandboxState.TAKEN
            ):
                sandbox.taken_at = now
                return sandbox
            self.discard(sandbox)
        return None

    async def acquire(self, key: PoolKey) -> Acquired:
        """取一个容器；池空了就同步冷启动一个。创建失败抛 DriverError。"""
        sandbox = self.take(key)
        cold = sandbox is None
        if sandbox is None:
            sandbox = await self._create_started(key)
            sandbox.advance(SandboxState.TAKEN)
            sandbox.taken_at = self._now()
            self.stats.cold_starts += 1
        else:
            self.stats.hits += 1
        self.schedule_refill(key)
        return Acquired(sandbox=sandbox, cold=cold)

    # ------------------------------------------------------------ 结束与删除

    async def finish(self, sandbox: Sandbox) -> ContainerState | None:
        """执行完：先 inspect 取退出码和 OOMKilled，再强删。inspect 失败时返回 None。"""
        sandbox.advance(SandboxState.FINISHED)
        state: ContainerState | None = None
        try:
            state = await self._driver.inspect(sandbox.id)
        except DriverError as exc:
            logger.warning("沙箱容器 inspect 失败：%s", exc)
        await self._dispose(sandbox)
        return state

    def discard(self, sandbox: Sandbox) -> None:
        """在后台强删。调用方被取消时也用它：删除不随请求一起被取消。"""
        idle = self._idle.get(sandbox.key)
        if idle is not None and sandbox in idle:
            idle.remove(sandbox)
        if not sandbox.removing:
            self._spawn(self._dispose(sandbox))

    def forget(self, sandbox: Sandbox) -> None:
        """清扫已经删掉的容器：从池和登记里去掉。"""
        idle = self._idle.get(sandbox.key)
        if idle is not None and sandbox in idle:
            idle.remove(sandbox)
        sandbox.removing = True
        sandbox.advance(SandboxState.REMOVED)
        self._live.pop(sandbox.id, None)

    async def _dispose(self, sandbox: Sandbox) -> None:
        if sandbox.removing:
            return
        sandbox.removing = True
        sandbox.advance(SandboxState.FINISHED)
        try:
            await self._driver.remove(sandbox.id)
        except DriverError as exc:
            # 删不掉的留给清扫：它不在登记里了，清扫按「不认识的容器」删
            logger.warning("沙箱容器删除失败，交给清扫：%s", exc)
        finally:
            sandbox.advance(SandboxState.REMOVED)
            self._live.pop(sandbox.id, None)

    # ------------------------------------------------------------ 创建与补充

    async def _create_started(self, key: PoolKey) -> Sandbox:
        await self._limiter.wait()
        config = container_config(
            key,
            workspace_mb=self._settings.workspace_mb,
            egress_socket=self._settings.egress_sandbox_socket,
            labels=self._labels,
        )
        container_id = await self._driver.create(config)
        sandbox = Sandbox(id=container_id, key=key, created_at=self._now())
        self._live[container_id] = sandbox
        try:
            await self._driver.start(container_id)
        except BaseException:
            self.discard(sandbox)
            raise
        return sandbox

    def fill(self) -> None:
        """把每个要预热的池补满（后台）。"""
        for key in self.warm_keys():
            self.schedule_refill(key)

    def schedule_refill(self, key: PoolKey) -> None:
        if self._closing or self._settings.warm_pool_size == 0 or key.image != self._image:
            return
        if key not in self.warm_keys():
            return
        task = self._refills.get(key)
        if task is None or task.done():
            self._refills[key] = self._spawn(self._refill(key))

    def _deficit(self, key: PoolKey) -> int:
        idle = len(self._idle.get(key, ()))
        return self._settings.warm_pool_size - idle - self._pending[key]

    async def _refill(self, key: PoolKey) -> None:
        while not self._closing and key.image == self._image and self._deficit(key) > 0:
            self._pending[key] += 1
            try:
                sandbox = await self._create_started(key)
            except DriverError as exc:
                self.stats.create_failures += 1
                logger.warning("预热池 %s 补容器失败，下次清扫时再补：%s", key.name, exc)
                return
            finally:
                self._pending[key] -= 1
            if self._closing or key.image != self._image:
                self.discard(sandbox)
                return
            sandbox.advance(SandboxState.IDLE)
            sandbox.idle_since = self._now()
            self._idle.setdefault(key, deque()).append(sandbox)

    # ------------------------------------------------------------ 维护

    def recycle_expired(self) -> int:
        """空闲太久的提前换掉，再补满。返回换掉的个数。"""
        now = self._now()
        expired = [
            sandbox
            for idle in self._idle.values()
            for sandbox in idle
            if now - sandbox.idle_since >= IDLE_RECYCLE_SECONDS
        ]
        for sandbox in expired:
            self.discard(sandbox)
        self.fill()
        return len(expired)

    def retarget(self, image: str) -> None:
        """运行镜像换了：旧镜像的空闲容器全部回收，按新镜像补满。"""
        if image == self._image:
            return
        logger.info("运行镜像变了，回收旧池")
        self._image = image
        stale = [sandbox for idle in self._idle.values() for sandbox in idle]
        for sandbox in stale:
            self.discard(sandbox)
        self._idle = {key: idle for key, idle in self._idle.items() if key.image == image}
        self.fill()

    async def settle(self) -> None:
        """等后台任务（补充、强删）都做完，做的过程中新起的也等。限时由调用方套。"""
        while self._tasks:
            await asyncio.wait(set(self._tasks))

    async def close(self) -> None:
        """停止补充，删掉还登记着的全部容器，等后台任务做完（有上限）。"""
        self._closing = True
        for sandbox in self.live():
            self.discard(sandbox)
        try:
            async with asyncio.timeout(SHUTDOWN_TIMEOUT_S):
                await self.settle()
        except TimeoutError:
            logger.warning("关闭预热池超时，剩下的容器交给下次启动时清理")

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(_log_failure)
        return task
