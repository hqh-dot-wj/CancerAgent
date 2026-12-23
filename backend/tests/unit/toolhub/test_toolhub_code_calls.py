"""ToolhubService.run_code（docs/design/executor-v1.md 8.3；app/toolhub/execution/code_calls.py）。

- 发给 executor 的请求：幂等键、CODE、SANDBOX、main，没有密钥、配置和域名；
- 超时取节点配置和 ctx.deadline 剩余时间中较小的那个；剩余时间用完、输入转不成 JSON、请求超过
  1 MiB 都不发；
- 响应和没拿到响应的映射成 CodeCallResult，不抛业务异常；被取消时照样抛出；aclose 关掉客户端；
- 经真的客户端（MockTransport）走一遍：读超时是实际执行上限加 5 秒。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_CODE,
    EXECUTION_STATUS_FAILED,
    EXECUTION_STATUS_SUCCEEDED,
    ISOLATION_SANDBOX,
    ExecuteRequest,
    ExecuteResponse,
    StreamPreview,
)
from app.toolhub.execution.code_calls import REQUEST_MAX_BYTES
from app.toolhub.executor.client import ExecutorClient, ExecutorReply
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.service import CodeCall, StreamText
from tests.helpers.toolhub_execution_fakes import Harness, ManualClock, build_harness

pytestmark = pytest.mark.unit

SOURCE = 'def main(text: str) -> dict:\n    return {"echo": text}\n'
NO_OUTPUT = StreamText(text="", truncated=False, total_bytes=0)
OK = ExecuteResponse(
    status=EXECUTION_STATUS_SUCCEEDED,
    output_json='{"echo": "你好", "n": 1.5}'.encode(),
    stdout=StreamPreview(text="hi\n", truncated=False, total_bytes=3),
    stderr=StreamPreview(text="w" * 10, truncated=True, total_bytes=70_000),
    duration_ms=42,
)


@dataclass
class FakeExecutor:
    """ExecutorCaller 的替身：按顺序给结果，用完了重复最后一个；可以让时钟走一段。"""

    replies: list[ExecutorReply] = field(default_factory=lambda: [OK])
    clock: ManualClock | None = None
    takes: float = 0.0
    requests: list[ExecuteRequest] = field(default_factory=list)
    closed: int = 0

    async def execute(self, request: ExecuteRequest) -> ExecutorReply:
        self.requests.append(request)
        if self.clock is not None:
            self.clock.advance(self.takes)
        return self.replies[min(len(self.requests), len(self.replies)) - 1]

    async def aclose(self) -> None:
        self.closed += 1


def _harness(settings: Settings, *replies: ExecutorReply) -> tuple[Harness, FakeExecutor]:
    fake = FakeExecutor(replies=list(replies) or [OK])
    harness = build_harness(settings, executor=fake)
    fake.clock = harness.clock
    return harness, fake


def _call(**overrides: Any) -> CodeCall:
    values: dict[str, Any] = {
        "source": SOURCE,
        "arguments": {"text": "你好"},
        "timeout_ms": 30_000,
    }
    return CodeCall(**(values | overrides))


async def test_the_request_carries_only_what_the_code_needs(test_settings: Settings) -> None:
    harness, fake = _harness(test_settings)
    await harness.service.run_code(_call(memory_mb=512), harness.ctx(key="idem-key-code-1"))

    (request,) = fake.requests
    assert request.request_id == "idem-key-code-1"
    assert request.run_id == "run_1"
    assert (request.kind, request.isolation) == (EXECUTION_KIND_CODE, ISOLATION_SANDBOX)
    assert (request.source, request.entry) == (SOURCE, "main")
    assert json.loads(request.arguments_json) == {"text": "你好"}
    assert request.arguments_json == '{"text": "你好"}'.encode()
    assert request.config_json == b""
    assert dict(request.secrets) == {}
    assert list(request.allowed_domains) == []
    assert (request.limits.timeout_ms, request.limits.memory_mb) == (30_000, 512)


async def test_no_inputs_is_an_empty_object(test_settings: Settings) -> None:
    harness, fake = _harness(test_settings)
    await harness.service.run_code(_call(arguments={}), harness.ctx())
    assert fake.requests[0].arguments_json == b"{}"


@pytest.mark.parametrize(
    ("seconds", "timeout_ms", "expected"),
    [(60.0, 30_000, 30_000), (2.5, 30_000, 2_500), (10.0, 1_000, 1_000)],
)
async def test_the_timeout_is_the_smaller_of_config_and_time_left(
    test_settings: Settings, seconds: float, timeout_ms: int, expected: int
) -> None:
    harness, fake = _harness(test_settings)
    await harness.service.run_code(_call(timeout_ms=timeout_ms), harness.ctx(seconds=seconds))
    assert fake.requests[0].limits.timeout_ms == expected


@pytest.mark.parametrize("seconds", [0.0, 0.0004, -3.0])
async def test_no_time_left_is_a_timeout_without_a_request(
    test_settings: Settings, seconds: float
) -> None:
    harness, fake = _harness(test_settings)
    result = await harness.service.run_code(_call(), harness.ctx(seconds=seconds))
    assert (result.status, result.error_code) == ("timeout", "TIMEOUT")
    assert result.error_message
    assert (result.stdout, result.stderr, result.elapsed_ms) == (NO_OUTPUT, NO_OUTPUT, 0)
    assert fake.requests == []


@pytest.mark.parametrize(
    "arguments",
    [{"x": float("nan")}, {"x": float("inf")}, {"x": object()}, {"x": {1, 2}}, {"x": "\ud800"}],
    ids=["nan", "inf", "object", "set", "surrogate"],
)
async def test_arguments_must_be_json(test_settings: Settings, arguments: dict[str, Any]) -> None:
    harness, fake = _harness(test_settings)
    result = await harness.service.run_code(_call(arguments=arguments), harness.ctx())
    assert (result.status, result.error_code) == ("failed", "EXECUTOR_ERROR")
    assert fake.requests == []


async def test_requests_over_1_mib_are_not_sent(test_settings: Settings) -> None:
    harness, fake = _harness(test_settings)
    big = {"text": "x" * REQUEST_MAX_BYTES}
    result = await harness.service.run_code(_call(arguments=big), harness.ctx())
    assert (result.status, result.error_code) == ("failed", "RESOURCE_LIMIT")
    assert result.error_message == "代码和输入合计超过 1 MiB"
    assert fake.requests == []

    just_fits = {"text": "x" * (REQUEST_MAX_BYTES - 1024)}
    await harness.service.run_code(_call(arguments=just_fits), harness.ctx())
    assert len(fake.requests) == 1


async def test_a_success_returns_the_object_and_the_streams(test_settings: Settings) -> None:
    harness, _ = _harness(test_settings)
    result = await harness.service.run_code(_call(), harness.ctx())
    assert result.status == "succeeded"
    assert result.output == {"echo": "你好", "n": 1.5}
    assert (result.error_code, result.error_message, result.traceback) == (None, None, None)
    assert result.stdout == StreamText(text="hi\n", truncated=False, total_bytes=3)
    assert result.stderr == StreamText(text="w" * 10, truncated=True, total_bytes=70_000)
    assert result.elapsed_ms == 42


async def test_elapsed_falls_back_to_the_platform_clock(test_settings: Settings) -> None:
    reply = ExecuteResponse(status=EXECUTION_STATUS_SUCCEEDED, output_json=b"{}")
    harness, fake = _harness(test_settings, reply)
    fake.takes = 1.25
    result = await harness.service.run_code(_call(), harness.ctx())
    assert (result.status, result.output, result.elapsed_ms) == ("succeeded", {}, 1250)


@pytest.mark.parametrize(
    "output_json",
    [b"[1, 2]", b'"text"', b"", b"{", b'{"x": NaN}', b'{"x": Infinity}'],
    ids=["array", "string", "empty", "broken", "nan", "infinity"],
)
async def test_a_success_must_be_a_json_object(test_settings: Settings, output_json: bytes) -> None:
    reply = ExecuteResponse(status=EXECUTION_STATUS_SUCCEEDED, output_json=output_json)
    harness, _ = _harness(test_settings, reply)
    result = await harness.service.run_code(_call(), harness.ctx())
    assert (result.status, result.output, result.error_code) == ("failed", None, "EXECUTOR_ERROR")


@pytest.mark.parametrize(
    ("error_code", "status", "code"),
    [
        ("CODE_ERROR", "failed", "CODE_ERROR"),
        ("TIMEOUT", "timeout", "TIMEOUT"),
        ("MEMORY_LIMIT", "failed", "MEMORY_LIMIT"),
        ("OUTPUT_INVALID", "failed", "OUTPUT_INVALID"),
        ("SANDBOX_BUSY", "failed", "SANDBOX_BUSY"),
        ("ISOLATION_UNAVAILABLE", "failed", "ISOLATION_UNAVAILABLE"),
        ("", "failed", "RUNNER_ERROR"),
    ],
)
async def test_executor_failures_keep_their_code(
    test_settings: Settings, error_code: str, status: str, code: str
) -> None:
    reply = ExecuteResponse(
        status=EXECUTION_STATUS_FAILED,
        error_code=error_code,
        error_message="ZeroDivisionError: division by zero",
        error_traceback='File "main.py", line 2, in main',
        stdout=StreamPreview(text="before\n", total_bytes=7),
        duration_ms=9,
    )
    harness, _ = _harness(test_settings, reply)
    result = await harness.service.run_code(_call(), harness.ctx())
    assert (result.status, result.error_code, result.output) == (status, code, None)
    assert result.error_message == "ZeroDivisionError: division by zero"
    assert result.traceback == 'File "main.py", line 2, in main'
    assert result.stdout.text == "before\n"
    assert result.elapsed_ms == 9


async def test_empty_failure_texts_are_none(test_settings: Settings) -> None:
    reply = ExecuteResponse(status=EXECUTION_STATUS_FAILED, error_code="RUNNER_ERROR")
    harness, _ = _harness(test_settings, reply)
    result = await harness.service.run_code(_call(), harness.ctx())
    assert (result.error_message, result.traceback) == (None, None)


@pytest.mark.parametrize(
    ("code", "status"),
    [
        (ExecutorCode.SANDBOX_ERROR, "failed"),
        (ExecutorCode.TIMEOUT, "timeout"),
        (ExecutorCode.RESOURCE_LIMIT, "failed"),
        (ExecutorCode.EXECUTOR_ERROR, "failed"),
    ],
)
async def test_missing_replies_become_results(
    test_settings: Settings, code: ExecutorCode, status: str
) -> None:
    harness, fake = _harness(test_settings, ExecutorFailure(code, "连不上工具执行服务"))
    fake.takes = 0.5
    result = await harness.service.run_code(_call(), harness.ctx())
    assert (result.status, result.error_code) == (status, code.value)
    assert result.error_message == "连不上工具执行服务"
    assert (result.output, result.traceback) == (None, None)
    assert (result.stdout, result.stderr, result.elapsed_ms) == (NO_OUTPUT, NO_OUTPUT, 500)


async def test_there_is_no_automatic_retry(test_settings: Settings) -> None:
    failure = ExecutorFailure(ExecutorCode.SANDBOX_ERROR, "连不上工具执行服务")
    harness, fake = _harness(test_settings, failure, OK)
    result = await harness.service.run_code(_call(), harness.ctx())
    assert result.error_code == "SANDBOX_ERROR"
    assert len(fake.requests) == 1


@dataclass
class HangingExecutor(FakeExecutor):
    sent: asyncio.Event = field(default_factory=asyncio.Event)

    async def execute(self, request: ExecuteRequest) -> ExecutorReply:
        self.requests.append(request)
        self.sent.set()
        await asyncio.Event().wait()
        raise AssertionError("不会走到这里")


async def test_cancellation_is_not_swallowed(test_settings: Settings) -> None:
    hanging = HangingExecutor()
    harness = build_harness(test_settings, executor=hanging)
    task = asyncio.create_task(harness.service.run_code(_call(), harness.ctx()))
    async with asyncio.timeout(5):
        await hanging.sent.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_aclose_closes_the_executor_client(test_settings: Settings) -> None:
    harness, fake = _harness(test_settings)
    await harness.service.aclose()
    assert fake.closed == 1


async def test_the_real_client_reads_for_the_limit_plus_5_seconds(test_settings: Settings) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=OK.SerializeToString())

    settings = test_settings.model_copy(update={"executor_base_url": "http://executor.test:8001"})
    client = ExecutorClient(settings, transport=httpx.MockTransport(handler))
    harness = build_harness(settings, executor=client)
    result = await harness.service.run_code(_call(), harness.ctx(seconds=7.5))
    await harness.service.aclose()

    assert result.output == {"echo": "你好", "n": 1.5}
    (request,) = seen
    assert ExecuteRequest.FromString(request.content).limits.timeout_ms == 7_500
    assert request.extensions["timeout"]["read"] == 12.5
