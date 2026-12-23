"""一次执行（docs/design/executor-v1.md 5.1）。

1. 按 isolation 选运行时，做不到就是 ISOLATION_UNAVAILABLE；
2. 取执行名额，排队超过 QUEUE_WAIT_MS 就是 SANDBOX_BUSY；
3. 声明了域名的先登记出网授权，出口代理不可用或者登记失败就是 SANDBOX_ERROR，不起容器；
   令牌放进这次请求的代理变量和脱敏名单，只随 stdin 上的那一行进沙箱（plan.request_line）；
4. 从池里取容器，池空了同步冷启动；
5. attach，先挂上 wait，再写一行请求；
6. 按上限读 stdout 上的结果帧，到截止时间加 KILL_GRACE 还没读完就 kill；
7. 等容器退出，inspect 取退出码和 OOMKilled，强删容器；
8. 撤销出网授权；
9. 用自己的时钟算耗时，映射成 ExecuteResponse，返回前整体脱敏一遍（frame.py）；
10. 池在后台补容器。
不管哪一步出错，第 7、8 步都照做；调用方被取消（平台断开连接）时在后台强删容器、撤销授权。
日志只记 ID、种类、池键、是否冷启动、各阶段耗时、错误码和退出码，不记请求体、源码、参数、输出。
"""

from __future__ import annotations

import asyncio
import enum
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from app.config import ExecutorSettings
from app.egress_client import EgressClient, EgressError, EgressGrant, new_grant
from app.frame import FRAME_MAX_BYTES, failure_response, parse_frame, response_from_frame
from app.generated.executor.v1 import executor_pb2
from app.plan import ExecutionPlan, request_line
from app.redact import Redactor, execution_redactor
from app.sandbox.driver import AttachedStream, ContainerState, DriverError, SandboxDriver
from app.sandbox.pool import PoolManager, Sandbox, SandboxState
from runner.protocol import (
    ISOLATION_UNAVAILABLE,
    KILL_GRACE_MS,
    MEMORY_LIMIT,
    RUNNER_ERROR,
    SANDBOX_BUSY,
    SANDBOX_ERROR,
    TIMEOUT,
    RunnerKind,
    RunnerResult,
)

logger = logging.getLogger(__name__)

MS_PER_SECOND = 1000
EXIT_WAIT_S = 10.0  # 读完结果帧以后等容器退出
KILL_WAIT_S = 10.0  # kill 以后等容器退出
WAIT_MARGIN_S = 30.0  # wait 请求自己的超时：截止时间之后再多给这么多
# 授权在取容器之前登记，有效期在执行截止加 KILL_GRACE 之外再多给取容器（冷启动）的时间；
# 正常由撤销作废，这个时限只兜撤销失败的底
ACQUIRE_ALLOWANCE_S = 30.0
LOG_ID_MAX_CHARS = 64
LOG_ID_UNSAFE = re.compile(r"[^A-Za-z0-9._:-]")

Clock = Callable[[], float]


def _ms(seconds: float) -> int:
    return max(0, round(seconds * MS_PER_SECOND))


def _log_id(value: str) -> str:
    """平台给的 ID 只用来记日志：去掉换行这类字符，截短。"""
    return LOG_ID_UNSAFE.sub("?", value[:LOG_ID_MAX_CHARS]) or "-"


class SandboxBusy(Exception):
    """排队超时。"""


class ReadStatus(enum.Enum):
    COMPLETE = "complete"  # 读到 EOF
    TOO_LARGE = "too_large"  # 超过 FRAME_MAX_BYTES
    TIMEOUT = "timeout"  # 截止时间加 KILL_GRACE 还没读完
    BROKEN = "broken"  # 连接出错


@dataclass(slots=True)
class Observation:
    """在沙箱外看到的这次执行。"""

    started: bool = False  # 请求已经写进去了
    read: ReadStatus = ReadStatus.BROKEN
    frame: bytes = b""
    killed: bool = False
    duration_ms: int = 0


@dataclass(slots=True)
class ExecutionRecord:
    """一次执行的日志：每次执行结束记一行。"""

    execution_id: str
    plan: ExecutionPlan
    pool: str = "-"
    cold: bool = False
    queue_ms: int = 0
    acquire_ms: int = 0
    run_ms: int = 0
    cleanup_ms: int = 0
    error_code: str = ""
    exit_code: int | None = None
    cancelled: bool = False

    def emit(self) -> None:
        logger.info(
            "execution id=%s request_id=%s run_id=%s kind=%s pool=%s cold=%s queue_ms=%d "
            "acquire_ms=%d run_ms=%d cleanup_ms=%d error_code=%s exit_code=%s cancelled=%s",
            self.execution_id,
            _log_id(self.plan.request_id),
            _log_id(self.plan.run_id),
            self.plan.kind,
            self.pool,
            self.cold,
            self.queue_ms,
            self.acquire_ms,
            self.run_ms,
            self.cleanup_ms,
            self.error_code or "-",
            "-" if self.exit_code is None else self.exit_code,
            self.cancelled,
        )


@dataclass(slots=True)
class ExecutionCounters:
    """每分钟汇总一次后清零。"""

    executions: int = 0
    busy: int = 0
    queue_ms_max: int = 0


class ConcurrencyGate:
    """最多 MAX_CONCURRENCY 个执行同时跑，排队最多等 QUEUE_WAIT_MS。"""

    def __init__(self, limit: int, wait_s: float, *, clock: Clock = time.monotonic) -> None:
        self._semaphore = asyncio.Semaphore(limit)
        self._wait_s = wait_s
        self._clock = clock

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[int]:
        """进入时拿到名额，产出排队等了多少毫秒；等不到抛 SandboxBusy。"""
        started = self._clock()
        try:
            async with asyncio.timeout(self._wait_s):
                await self._semaphore.acquire()
        except TimeoutError:
            raise SandboxBusy from None
        try:
            yield _ms(self._clock() - started)
        finally:
            self._semaphore.release()


@dataclass(frozen=True, slots=True)
class Launch:
    """写给运行器的那一行，和这次执行的脱敏名单。都不进 repr。"""

    line: bytes = field(repr=False)
    redactor: Redactor = field(repr=False)


@dataclass(frozen=True, slots=True)
class FrameRead:
    status: ReadStatus
    data: bytes = b""


async def read_frame(stream: AttachedStream, *, timeout_s: float, max_bytes: int) -> FrameRead:
    """读 stdout 直到 EOF：超时、超过上限、连接出错都不抛，按状态返回。"""
    chunks: list[bytes] = []
    size = 0
    try:
        async with asyncio.timeout(timeout_s):
            while (chunk := await stream.read()) is not None:
                size += len(chunk)
                if size > max_bytes:
                    return FrameRead(ReadStatus.TOO_LARGE)
                chunks.append(chunk)
    except TimeoutError:
        return FrameRead(ReadStatus.TIMEOUT)
    except DriverError as exc:
        logger.warning("读结果帧时连接出错：%s", exc)
        return FrameRead(ReadStatus.BROKEN)
    return FrameRead(ReadStatus.COMPLETE, b"".join(chunks))


def _verdict(
    observation: Observation, state: ContainerState | None, frame: RunnerResult | None
) -> str | None:
    """executor 自己判定的错误码；以沙箱外看到的为准，结果帧只当数据。"""
    if state is not None and state.oom_killed:
        return MEMORY_LIMIT
    if observation.read is ReadStatus.TIMEOUT:
        return TIMEOUT
    if observation.read is not ReadStatus.COMPLETE or state is None or state.exit_code != 0:
        return RUNNER_ERROR
    return RUNNER_ERROR if frame is None else None


def interpret(
    observation: Observation, state: ContainerState | None, kind: RunnerKind, redactor: Redactor
) -> executor_pb2.ExecuteResponse:
    """把沙箱外看到的和结果帧合成响应，按这次执行的名单脱敏。"""
    if not observation.started:
        return failure_response(SANDBOX_ERROR)
    frame = None
    if observation.read is ReadStatus.COMPLETE:
        frame = parse_frame(observation.frame, kind)
    code = _verdict(observation, state, frame)
    duration_ms = observation.duration_ms
    if code is not None or frame is None:
        return failure_response(
            code or RUNNER_ERROR, duration_ms=duration_ms, frame=frame, redactor=redactor
        )
    return response_from_frame(frame, duration_ms=duration_ms, redactor=redactor)


def _consume(task: asyncio.Task[int]) -> None:
    """后台的 wait 结果不一定有人取，取掉它，免得 asyncio 报「没人取的异常」。"""
    if not task.cancelled():
        task.exception()


class ExecutionService:
    """跑一次执行。驱动、池和出网授权从外面传进来，单元测试用假驱动。"""

    def __init__(
        self,
        *,
        driver: SandboxDriver,
        pools: PoolManager,
        egress: EgressClient,
        settings: ExecutorSettings,
        kill_grace_s: float = KILL_GRACE_MS / MS_PER_SECOND,
    ) -> None:
        self._driver = driver
        self._pools = pools
        self._egress = egress
        self._kill_grace_s = kill_grace_s
        self._revocations: set[asyncio.Task[None]] = set()
        self._gate = ConcurrencyGate(
            settings.max_concurrency, settings.queue_wait_ms / MS_PER_SECOND
        )
        self.counters = ExecutionCounters()

    def take_counters(self) -> ExecutionCounters:
        counters, self.counters = self.counters, ExecutionCounters()
        return counters

    async def execute(self, plan: ExecutionPlan) -> executor_pb2.ExecuteResponse:
        record = ExecutionRecord(execution_id=uuid.uuid4().hex, plan=plan)
        self.counters.executions += 1
        try:
            response = await self._execute(plan, record)
        except asyncio.CancelledError:
            record.cancelled = True
            raise
        finally:
            record.emit()
        return response

    async def _execute(
        self, plan: ExecutionPlan, record: ExecutionRecord
    ) -> executor_pb2.ExecuteResponse:
        if plan.isolation != executor_pb2.ISOLATION_SANDBOX:
            record.error_code = ISOLATION_UNAVAILABLE
            return failure_response(ISOLATION_UNAVAILABLE)
        try:
            async with self._gate.slot() as waited:
                record.queue_ms = waited
                self.counters.queue_ms_max = max(self.counters.queue_ms_max, waited)
                response = await self._execute_in_slot(plan, record)
        except SandboxBusy:
            self.counters.busy += 1
            response = failure_response(SANDBOX_BUSY)
        record.error_code = response.error_code
        return response

    async def _execute_in_slot(
        self, plan: ExecutionPlan, record: ExecutionRecord
    ) -> executor_pb2.ExecuteResponse:
        if not plan.egress:
            launch = Launch(line=plan.line, redactor=execution_redactor(plan.secrets))
            return await self._start(plan, record, launch)
        if not self._egress.available:
            logger.warning("沙箱出口代理不可用，声明了域名的执行不起容器")
            return failure_response(SANDBOX_ERROR)
        expires_at = (
            time.time() + plan.timeout_ms / MS_PER_SECOND + self._kill_grace_s + ACQUIRE_ALLOWANCE_S
        )
        grant = new_grant(record.execution_id, plan.allowed_domains, expires_at)
        try:
            return await self._start_with_grant(plan, record, grant)
        finally:
            # 登记过就撤销：成功、失败、超时、被取消都走这里（登记超时的，代理那边可能已经登记上了）
            await self._revoke(grant.execution_id)

    async def _start_with_grant(
        self, plan: ExecutionPlan, record: ExecutionRecord, grant: EgressGrant
    ) -> executor_pb2.ExecuteResponse:
        try:
            await self._egress.register(grant)
        except EgressError as exc:
            logger.warning("出网授权登记失败：%s", exc)
            return failure_response(SANDBOX_ERROR)
        launch = Launch(
            line=request_line(plan, grant.token),
            redactor=execution_redactor(plan.secrets, grant.token),
        )
        return await self._start(plan, record, launch)

    async def _revoke(self, execution_id: str) -> None:
        """撤销授权。放到后台跑再 shield：调用方被取消时撤销照样做完。"""
        task = asyncio.create_task(self._revoke_now(execution_id))
        self._revocations.add(task)
        task.add_done_callback(self._revocations.discard)
        await asyncio.shield(task)

    async def _revoke_now(self, execution_id: str) -> None:
        try:
            await self._egress.revoke(execution_id)
        except EgressError as exc:
            logger.warning("撤销出网授权失败，令牌到期后由代理作废：%s", exc)

    async def _start(
        self, plan: ExecutionPlan, record: ExecutionRecord, launch: Launch
    ) -> executor_pb2.ExecuteResponse:
        key = self._pools.key_for(egress=plan.egress, tier_mb=plan.tier_mb)
        record.pool = key.name
        started = time.monotonic()
        try:
            acquired = await self._pools.acquire(key)
        except DriverError as exc:
            logger.warning("沙箱容器起不来：%s", exc)
            return failure_response(SANDBOX_ERROR)
        record.cold = acquired.cold
        record.acquire_ms = _ms(time.monotonic() - started)
        return await self._run(acquired.sandbox, plan, record, launch=launch)

    async def _run(
        self, sandbox: Sandbox, plan: ExecutionPlan, record: ExecutionRecord, *, launch: Launch
    ) -> executor_pb2.ExecuteResponse:
        deadline_s = plan.timeout_ms / MS_PER_SECOND + self._kill_grace_s
        sandbox.expires_at = time.monotonic() + deadline_s
        try:
            observation = await self._drive(sandbox, launch.line, deadline_s)
            cleanup_started = time.monotonic()
            state = await self._pools.finish(sandbox)
        except BaseException:
            # 被取消（平台断开连接）或者意外出错：在后台强删，不随请求一起被取消
            self._pools.discard(sandbox)
            raise
        record.run_ms = observation.duration_ms
        record.cleanup_ms = _ms(time.monotonic() - cleanup_started)
        record.exit_code = state.exit_code if state is not None else None
        return interpret(observation, state, plan.kind, launch.redactor)

    async def _drive(self, sandbox: Sandbox, line: bytes, deadline_s: float) -> Observation:
        observation = Observation()
        try:
            async with self._driver.attach(sandbox.id) as stream:
                waiter = asyncio.create_task(
                    self._driver.wait(sandbox.id, deadline_s + WAIT_MARGIN_S)
                )
                waiter.add_done_callback(_consume)
                try:
                    await self._converse(
                        stream, sandbox, line=line, deadline_s=deadline_s, observation=observation
                    )
                    await self._settle(sandbox, waiter, observation)
                finally:
                    waiter.cancel()
        except DriverError as exc:
            # attach 或写请求失败：用户代码还没开始跑
            logger.warning("沙箱容器 attach 或写请求失败：%s", exc)
        return observation

    async def _converse(
        self,
        stream: AttachedStream,
        sandbox: Sandbox,
        *,
        line: bytes,
        deadline_s: float,
        observation: Observation,
    ) -> None:
        await stream.write(line)
        sandbox.advance(SandboxState.RUNNING)
        observation.started = True
        begin = time.monotonic()
        read = await read_frame(stream, timeout_s=deadline_s, max_bytes=FRAME_MAX_BYTES)
        observation.duration_ms = _ms(time.monotonic() - begin)
        observation.read = read.status
        observation.frame = read.data
        if read.status is not ReadStatus.COMPLETE:
            await self._kill(sandbox, observation)

    async def _settle(
        self, sandbox: Sandbox, waiter: asyncio.Task[int], observation: Observation
    ) -> None:
        """等容器退出；等不到就 kill，再等一会儿。"""
        done, _ = await asyncio.wait({waiter}, timeout=EXIT_WAIT_S)
        if done:
            return
        await self._kill(sandbox, observation)
        await asyncio.wait({waiter}, timeout=KILL_WAIT_S)

    async def _kill(self, sandbox: Sandbox, observation: Observation) -> None:
        observation.killed = True
        try:
            await self._driver.kill(sandbox.id)
        except DriverError as exc:
            logger.warning("沙箱容器 kill 失败，交给强删：%s", exc)
