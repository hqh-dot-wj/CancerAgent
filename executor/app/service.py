"""executor 的运行时装配（docs/design/executor-v1.md 第 3 节、5.6），lifespan 里用。

启动：
1. 安全基线（config.baseline_problems）：生产和预发有一项不满足就拒绝启动；
2. 建驱动，按标签强删残留的沙箱容器；
3. 自检（sandbox/selfcheck.py）：生产和预发不过就拒绝启动；开发环境照样起来，但不就绪；
4. 探一次沙箱出口代理（egress_client.py），装配预热池和执行服务，在后台预热；
   每分钟清扫一次、跟一次镜像（连同里面的运行环境清单）、补池、探一次出口代理、记一行汇总；
   探活时发现代理重启过（重建了 socket），换掉空闲的出网沙箱。
出口代理不可用不影响就绪：断网的执行照常，声明了域名的执行返回 SANDBOX_ERROR，也不预热出网池。
runc 是开发模式：启动日志和 /readyz 的 runtime 里写明，生产和预发的配置下拒绝启动。
"""

from __future__ import annotations

import asyncio
import logging

from app.config import ExecutorSettings, baseline_problems
from app.egress_client import EgressClient, build_egress
from app.execution import (
    MS_PER_SECOND,
    ConcurrencyGate,
    ExecutionCounters,
    ExecutionService,
)
from app.generated.executor.v1 import executor_pb2
from app.runtimes import ManifestError, RuntimeManifest, read_runtime
from app.sandbox.docker import DockerDriver
from app.sandbox.driver import DriverError, SandboxDriver, managed_labels
from app.sandbox.fake import FakeDriver
from app.sandbox.pool import PoolManager
from app.sandbox.reaper import SWEEP_INTERVAL_S, Reaper, remove_all_managed
from app.sandbox.selfcheck import VersionReader, read_runsc_version, run_selfcheck
from app.sandbox.spec import RUNC
from runner.protocol import KILL_GRACE_MS

logger = logging.getLogger(__name__)

DEFAULT_KILL_GRACE_S = KILL_GRACE_MS / MS_PER_SECOND


class StartupRefused(RuntimeError):
    """生产和预发的安全基线或自检没通过。"""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("executor 拒绝启动：" + "；".join(problems))
        self.problems = tuple(problems)


def build_driver(settings: ExecutorSettings) -> SandboxDriver:
    if settings.sandbox_driver == "fake":
        return FakeDriver()
    return DockerDriver(settings.docker_url)


class ExecutorService:
    """一个 executor 进程的全部运行时状态。"""

    def __init__(
        self,
        settings: ExecutorSettings,
        driver: SandboxDriver,
        *,
        egress: EgressClient | None = None,
        kill_grace_s: float = DEFAULT_KILL_GRACE_S,
    ) -> None:
        self.settings = settings
        self.driver = driver
        self.egress: EgressClient = egress if egress is not None else build_egress(settings)
        self.problems: list[str] = []
        self.pools: PoolManager | None = None
        self.executions: ExecutionService | None = None
        self.runtime: RuntimeManifest | None = None  # 运行镜像里的运行环境，自检时读出来
        # 同时占着内存的大请求（body.py、api.py）；等名额和等执行名额用同一个时限
        self.bodies = ConcurrencyGate(
            settings.max_large_bodies, settings.queue_wait_ms / MS_PER_SECOND
        )
        self._kill_grace_s = kill_grace_s
        self._reaper: Reaper | None = None
        self._loop_task: asyncio.Task[None] | None = None

    @property
    def ready(self) -> bool:
        return not self.problems and self.executions is not None

    def pool_status(self) -> list[executor_pb2.PoolStatus]:
        if self.pools is None:
            return []
        counts = self.pools.idle_counts()
        return [executor_pb2.PoolStatus(key=name, idle=idle) for name, idle in counts.items()]

    # ------------------------------------------------------------ 启动与关闭

    async def start(self, *, read_version: VersionReader = read_runsc_version) -> None:
        self.problems = baseline_problems(self.settings)
        self._refuse_if_production()
        if self.settings.sandbox_runtime == RUNC:
            logger.warning("runtime=runc：开发模式，沙箱不是 gVisor，只能在开发环境用")
        try:
            await remove_all_managed(self.driver, managed_labels(self.settings.extra_label_map))
        except DriverError as exc:
            self.problems.append(f"启动清理失败：{exc.detail}")
        check = await run_selfcheck(self.driver, self.settings, read_version=read_version)
        self.problems = list(dict.fromkeys([*self.problems, *check.problems]))
        self._refuse_if_production()
        if self.problems or check.image_id is None or check.runtime is None:
            logger.warning("executor 没有就绪：%s", "；".join(self.problems))
            return
        egress = await self.egress.ping()
        self._assemble(check.image_id, check.runtime)
        logger.info("executor 就绪：runtime=%s egress=%s", self.settings.sandbox_runtime, egress)

    def _refuse_if_production(self) -> None:
        if self.problems and self.settings.is_production:
            raise StartupRefused(self.problems)

    def _assemble(self, image_id: str, runtime: RuntimeManifest) -> None:
        pools = PoolManager(
            self.driver,
            settings=self.settings,
            image=image_id,
            egress_enabled=self.egress.available,
        )
        self.pools = pools
        self.runtime = runtime
        self.executions = ExecutionService(
            driver=self.driver,
            pools=pools,
            egress=self.egress,
            settings=self.settings,
            kill_grace_s=self._kill_grace_s,
            runtimes=(runtime.name,),
        )
        self._reaper = Reaper(self.driver, pools)
        pools.fill()
        self._loop_task = asyncio.create_task(self._maintain())

    async def close(self) -> None:
        if self._loop_task is not None:
            self._loop_task.cancel()
            await asyncio.wait({self._loop_task})
        if self.pools is not None:
            await self.pools.close()
        await self.driver.close()

    # ------------------------------------------------------------ 维护

    async def _maintain(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_INTERVAL_S)
            await self.tick()

    async def tick(self) -> None:
        """一次维护：清扫、跟镜像、补池、探出口代理（重启过就换掉出网池）、记汇总。"""
        pools, reaper = self.pools, self._reaper
        if pools is None or reaper is None:
            return
        try:
            await reaper.sweep()
            await self._follow_image(pools)
        except DriverError as exc:
            logger.warning("清扫失败，下一分钟再试：%s", exc)
        pools.recycle_expired()
        generation = self.egress.generation
        await self.egress.ping()
        if self.egress.generation != generation:
            self._replace_egress_pools(pools)
        self._log_summary(pools)

    def _replace_egress_pools(self, pools: PoolManager) -> None:
        """出口代理重启过：空闲的出网沙箱挂的是旧的 sandbox.sock，连上去被拒，全部换掉再补满。

        正在跑的不动；它们这次出网会失败，跑完就删。
        """
        replaced = 0
        for key in pools.warm_keys():
            if not key.egress:
                continue
            while (sandbox := pools.take(key)) is not None:
                pools.discard(sandbox)
                replaced += 1
        pools.fill()
        logger.warning("沙箱出口代理重启过，换掉了 %d 个空闲的出网沙箱", replaced)

    async def _follow_image(self, pools: PoolManager) -> None:
        """开发机重建了运行镜像的标签时，旧池整个回收，运行环境清单也重读。生产按摘要引用，不会变。

        新镜像的清单读不出来就先不换：换过去以后，报给平台的库和实际的对不上。
        """
        image_id = await self.driver.image_id(self.settings.runtime_image)
        if image_id is None:
            logger.warning("运行镜像不在本地了，新的容器会建不起来")
            return
        if image_id == pools.image:
            return
        try:
            runtime = await read_runtime(self.driver, image_id, pools.labels)
        except ManifestError as exc:
            logger.warning("运行镜像换了，但里面的运行环境清单不可用，先不换：%s", exc)
            return
        self._use_runtime(runtime)
        pools.retarget(image_id)

    def _use_runtime(self, runtime: RuntimeManifest) -> None:
        self.runtime = runtime
        if self.executions is not None:
            self.executions.runtimes = (runtime.name,)

    def _log_summary(self, pools: PoolManager) -> None:
        stats = pools.take_stats()
        executions = self.executions
        counters = executions.take_counters() if executions is not None else ExecutionCounters()
        idle = ",".join(f"{name}:{count}" for name, count in pools.idle_counts().items())
        logger.info(
            "summary idle=%s hits=%d cold_starts=%d create_failures=%d executions=%d busy=%d "
            "queue_ms_max=%d egress=%s",
            idle,
            stats.hits,
            stats.cold_starts,
            stats.create_failures,
            counters.executions,
            counters.busy,
            counters.queue_ms_max,
            self.egress.available,
        )
