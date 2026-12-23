"""和沙箱里的运行器交换数据（docs/design/executor-v1.md 5.4，store-v1.md 8.2）。

- 写请求：先写那一行，带包的再按顺序写包和工作区；分小块写，整体限时。全部写完才算开始执行，
  写不完就是沙箱没起来：运行器收齐之前不会跑用户代码，平台可以重试；
- 读结果：读 stdout 直到 EOF，边读边数。脚本的结果帧后面可以跟一块快照，上限更大；
- 合成响应：以沙箱外看到的（超时、OOMKilled、退出码）为准，结果帧只当数据。
"""

from __future__ import annotations

import asyncio
import enum
import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

from app.frame import FRAME_MAX_BYTES, failure_response, parse_frame, response_from_frame
from app.generated.executor.v1 import executor_pb2
from app.plan import ExecutionPlan, Payload
from app.redact import Redactor
from app.sandbox.driver import AttachedStream, ContainerState, DriverError
from app.script_frame import SCRIPT_FRAME_MAX_BYTES, add_script_result, parse_script_frame
from runner.protocol import (
    KIND_SCRIPT,
    MEMORY_LIMIT,
    RUNNER_ERROR,
    SANDBOX_ERROR,
    TIMEOUT,
    RunnerKind,
    RunnerResult,
)

logger = logging.getLogger(__name__)

WRITE_CHUNK_BYTES = 256 * 1024


@dataclass(frozen=True, slots=True)
class Launch:
    """写给运行器的那一行、后面的包和工作区，以及这次执行的脱敏名单。都不进 repr。"""

    line: bytes = field(repr=False)
    redactor: Redactor = field(repr=False)
    payload: Payload | None = field(default=None, repr=False)


class ReadStatus(enum.Enum):
    COMPLETE = "complete"  # 读到 EOF
    TOO_LARGE = "too_large"  # 超过上限
    TIMEOUT = "timeout"  # 截止时间加 KILL_GRACE 还没读完
    BROKEN = "broken"  # 连接出错


@dataclass(slots=True)
class Observation:
    """在沙箱外看到的这次执行。"""

    started: bool = False  # 请求已经全部写进去了
    read: ReadStatus = ReadStatus.BROKEN
    frame: bytes = field(default=b"", repr=False)
    killed: bool = False
    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class FrameRead:
    status: ReadStatus
    data: bytes = field(default=b"", repr=False)


def _pieces(payload: Payload) -> Iterator[memoryview]:
    for block in (payload.package, payload.workspace):
        view = memoryview(block)
        for start in range(0, len(view), WRITE_CHUNK_BYTES):
            yield view[start : start + WRITE_CHUNK_BYTES]


async def write_request(stream: AttachedStream, launch: Launch, *, payload_s: float) -> float:
    """写那一行，再写包和工作区；写完就放掉它们。返回写包和工作区用了几秒，不带包的是 0。

    连接出错，或者包和工作区在 payload_s 秒内没有写完，都抛 DriverError。
    """
    await stream.write(launch.line)
    if launch.payload is None:
        return 0.0
    begin = time.monotonic()
    try:
        async with asyncio.timeout(payload_s):
            for piece in _pieces(launch.payload):
                await stream.write(bytes(piece))
    except TimeoutError:
        raise DriverError("write", f"{payload_s:g} 秒内没有写完包和工作区") from None
    launch.payload.release()
    return time.monotonic() - begin


def frame_limit(kind: RunnerKind) -> int:
    """读这种执行的结果帧最多读多少字节。"""
    return SCRIPT_FRAME_MAX_BYTES if kind == KIND_SCRIPT else FRAME_MAX_BYTES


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


def _parse(raw: bytes, plan: ExecutionPlan) -> tuple[RunnerResult | None, bytes]:
    if plan.kind == KIND_SCRIPT:
        return parse_script_frame(raw)
    return parse_frame(raw, plan.kind, packaged=plan.payload is not None), b""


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
    observation: Observation,
    state: ContainerState | None,
    plan: ExecutionPlan,
    redactor: Redactor,
) -> executor_pb2.ExecuteResponse:
    """把沙箱外看到的和结果帧合成响应，按这次执行的名单脱敏。"""
    if not observation.started:
        return failure_response(SANDBOX_ERROR)
    frame: RunnerResult | None = None
    snapshot = b""
    if observation.read is ReadStatus.COMPLETE:
        frame, snapshot = _parse(observation.frame, plan)
    code = _verdict(observation, state, frame)
    duration_ms = observation.duration_ms
    if code is not None or frame is None:
        return failure_response(
            code or RUNNER_ERROR, duration_ms=duration_ms, frame=frame, redactor=redactor
        )
    response = response_from_frame(frame, duration_ms=duration_ms, redactor=redactor)
    if plan.kind == KIND_SCRIPT:
        add_script_result(response, frame, snapshot, redactor)
    return response
