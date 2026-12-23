"""带包的执行（store-v1.md 8.1、8.2）：写块、摘要和运行环境的检查、脚本结果的映射。用假驱动。"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from app import exchange, execution
from app.egress_client import UnavailableEgress
from app.exchange import WRITE_CHUNK_BYTES, Launch, write_request
from app.execution import ExecutionService
from app.generated.executor.v1 import executor_pb2
from app.plan import Payload
from app.redact import MARKER, NO_REDACTION
from app.sandbox.driver import DriverError
from app.sandbox.fake import Behavior, FakeDriver, FakeRun, failure_frame, script_reply
from app.sandbox.pool import PoolManager
from app.validation import validate_request
from runner.protocol import ChangeInfo
from tests.package_support import function_fields, noise, script_fields
from tests.redaction_support import SECRET
from tests.support import make_request, make_settings

SUCCEEDED = executor_pb2.EXECUTION_STATUS_SUCCEEDED
PACKAGE = b"PK-package-bytes"
SNAPSHOT = b"\x1f\x8b\nnew\n\nsnapshot"
RUNTIME = "python-3.13"
CHANGES: list[ChangeInfo] = [
    {"path": "a.txt", "size": 3, "kind": "added"},
    {"path": "b.txt", "size": 0, "kind": "deleted"},
]
LIMITS = executor_pb2.ExecutionLimits(timeout_ms=100, memory_mb=256)
KILL_GRACE_S = 0.05

Run = Callable[..., Awaitable[executor_pb2.ExecuteResponse]]


@asynccontextmanager
async def _service(driver: FakeDriver) -> AsyncIterator[Run]:
    settings = make_settings(warm_pool_size=0)
    pools = PoolManager(
        driver, settings=settings, image="sha256:img", egress_enabled=False, create_rate=1e6
    )
    service = ExecutionService(
        driver=driver,
        pools=pools,
        egress=UnavailableEgress(),
        settings=settings,
        kill_grace_s=KILL_GRACE_S,
        runtimes=(RUNTIME,),
    )

    async def _run(**fields: Any) -> executor_pb2.ExecuteResponse:
        return await service.execute(validate_request(make_request(**fields), settings))

    try:
        yield _run
    finally:
        await pools.close()


async def _run(
    behavior: Behavior | FakeRun | None = None, **fields: Any
) -> tuple[executor_pb2.ExecuteResponse, FakeDriver]:
    if isinstance(behavior, FakeRun):
        reply = behavior
        driver = FakeDriver(behavior=lambda _: reply)
    else:
        driver = FakeDriver(behavior=behavior) if behavior else FakeDriver()
    async with _service(driver) as run:
        response = await run(**fields)
    assert driver.containers == {}
    return response, driver


# ---------------------------------------------------------------- 写请求


async def test_package_and_workspace_follow_the_line() -> None:
    package, workspace = noise(700_000), noise(300_000, b"workspace")
    response, driver = await _run(**script_fields(package, workspace=workspace))
    assert response.status == SUCCEEDED
    sizes = {"package": len(package), "workspace": len(workspace)}
    assert json.loads(driver.requests[0])["blocks"] == sizes
    assert driver.blocks == [package + workspace]
    chunks = -(-len(package) // WRITE_CHUNK_BYTES) - (-len(workspace) // WRITE_CHUNK_BYTES)
    assert driver.calls["write"] == 1 + chunks


async def test_requests_without_a_package_write_only_the_line() -> None:
    _, driver = await _run()
    assert driver.blocks == [b""]
    assert driver.calls["write"] == 1


async def test_nothing_of_the_request_is_in_the_container_config() -> None:
    fields = script_fields(PACKAGE, workspace=b"SNAP-MARK", args=["ARG-MARK"])
    _, driver = await _run(**fields, secrets={"API_KEY": SECRET})
    text = repr(driver.created)
    for marker in ("PK-package", "SNAP-MARK", "ARG-MARK", SECRET, "run.py"):
        assert marker not in text


async def test_connection_lost_while_writing_blocks() -> None:
    """运行器收齐之前不会跑用户代码：中途断开就是沙箱没起来，平台可以重试。"""
    driver = FakeDriver()
    driver.break_after = 400_000
    async with _service(driver) as run:
        response = await run(**script_fields(noise(700_000)))
    assert response.error_code == "SANDBOX_ERROR"
    assert driver.requests == []
    assert driver.containers == {}


async def test_blocks_are_dropped_once_written() -> None:
    payload = Payload(package=PACKAGE, workspace=b"x")
    written: list[bytes] = []

    class _Stream:
        async def write(self, data: bytes) -> None:
            written.append(data)

        async def read(self) -> bytes | None:
            return None

    await write_request(_Stream(), Launch(b"{}\n", NO_REDACTION, payload), payload_s=5)
    assert written == [b"{}\n", PACKAGE, b"x"]
    assert (payload.package, payload.workspace) == (b"", b"")


async def test_slow_writes_are_given_up() -> None:
    class _Stuck:
        async def write(self, data: bytes) -> None:
            if data != b"{}\n":
                await asyncio.sleep(60)

        async def read(self) -> bytes | None:
            return None

    launch = Launch(b"{}\n", NO_REDACTION, Payload(package=PACKAGE))
    with pytest.raises(DriverError, match="没有写完"):
        await write_request(_Stuck(), launch, payload_s=0.05)


async def test_writing_time_counts_against_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """平台只多等 15 秒：写包和工作区用掉的，要从等结果的时间里扣。不带包的照旧，不扣。"""
    waited: list[float] = []
    real_write, real_read = execution.write_request, execution.read_frame

    async def _write(stream: Any, launch: Launch, *, payload_s: float) -> float:
        spent_s = await real_write(stream, launch, payload_s=payload_s)
        return spent_s if launch.payload is None else 4.0

    async def _read(*args: Any, timeout_s: float, **kwargs: Any) -> Any:
        waited.append(timeout_s)
        return await real_read(*args, timeout_s=timeout_s, **kwargs)

    monkeypatch.setattr(execution, "write_request", _write)
    monkeypatch.setattr(execution, "read_frame", _read)
    await _run(**script_fields(noise(1_000_000)), limits=LIMITS)
    await _run(limits=LIMITS)
    plain = LIMITS.timeout_ms / 1000 + KILL_GRACE_S
    assert waited == pytest.approx([plain + execution.PAYLOAD_ALLOWANCE_S - 4.0, plain])


# ---------------------------------------------------------------- 不起容器的失败


async def test_wrong_digest_is_package_invalid() -> None:
    fields = {**function_fields(PACKAGE, "app:run"), "package_sha256": "0" * 64}
    response, driver = await _run(**fields)
    assert response.error_code == "PACKAGE_INVALID"
    assert response.error_message == "包的内容和摘要对不上"
    assert driver.created == []


async def test_runtime_must_be_known() -> None:
    response, driver = await _run(runtime="python-3.99")
    assert (response.error_code, driver.created) == ("RUNTIME_UNAVAILABLE", [])
    response, _ = await _run(runtime=RUNTIME)
    assert response.status == SUCCEEDED


# ---------------------------------------------------------------- 结果


async def test_script_result_is_mapped() -> None:
    reply = script_reply(exit_code=7, stdout="done\n", changes=CHANGES, snapshot=SNAPSHOT)
    response, _ = await _run(FakeRun(stdout=reply), **script_fields(PACKAGE))
    assert (response.status, response.error_code) == (SUCCEEDED, "")
    assert (response.exit_code, response.output_json) == (7, b"")
    assert response.stdout.text == "done\n"
    assert response.workspace == SNAPSHOT
    assert [(c.path, c.size, c.kind) for c in response.changes] == [
        ("a.txt", 3, "added"),
        ("b.txt", 0, "deleted"),
    ]


async def test_script_output_and_paths_are_redacted_but_the_snapshot_is_not() -> None:
    snapshot = b"file with " + SECRET.encode()
    changes: list[ChangeInfo] = [{"path": f"{SECRET}.txt", "size": 1, "kind": "added"}]
    reply = script_reply(stdout=f"key {SECRET}", changes=changes, snapshot=snapshot)
    fields = script_fields(PACKAGE, secrets={"API_KEY": SECRET})
    response, _ = await _run(FakeRun(stdout=reply), **fields)
    assert response.stdout.text == f"key {MARKER}"
    assert response.changes[0].path == f"{MARKER}.txt"
    assert response.workspace == snapshot


async def test_nothing_of_the_payload_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    reply = script_reply(stdout="OUT-MARK", changes=CHANGES, snapshot=b"NEW-MARK")
    fields = script_fields(PACKAGE, workspace=b"OLD-MARK", args=["ARG-MARK"])
    await _run(FakeRun(stdout=reply), **fields, secrets={"API_KEY": SECRET})
    assert "kind=script" in caplog.text
    for marker in ("PK-package", "OLD-MARK", "NEW-MARK", "OUT-MARK", "ARG-MARK", "a.txt", SECRET):
        assert marker not in caplog.text


@pytest.mark.parametrize(
    "stdout",
    [
        script_reply(changes=CHANGES, snapshot=SNAPSHOT)[:-1],
        script_reply(changes=CHANGES, snapshot=SNAPSHOT) + b"x",
        script_reply(changes=CHANGES, snapshot=SNAPSHOT).partition(b"\n")[0],
        b"",
        failure_frame("CODE_ERROR"),
    ],
    ids=["short", "long", "missing", "empty", "plain-frame"],
)
async def test_bad_script_frames_are_runner_errors(stdout: bytes) -> None:
    response, _ = await _run(FakeRun(stdout=stdout), **script_fields(PACKAGE))
    assert response.error_code == "RUNNER_ERROR"
    assert (response.workspace, len(response.changes)) == (b"", 0)


async def test_script_reply_over_the_limit_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exchange, "SCRIPT_FRAME_MAX_BYTES", 1000)
    reply = script_reply(snapshot=bytes(2000))
    response, driver = await _run(FakeRun(stdout=reply, hang=True), **script_fields(PACKAGE))
    assert response.error_code == "RUNNER_ERROR"
    assert driver.calls["kill"] >= 1


async def test_unpack_failure_reported_by_the_runner() -> None:
    fields = function_fields(PACKAGE, "app:run")
    reply = failure_frame("PACKAGE_INVALID", "路径 '../x' 有空段、. 或 ..")
    response, _ = await _run(FakeRun(stdout=reply), **fields)
    assert response.error_code == "PACKAGE_INVALID"
    assert response.error_message == "路径 '../x' 有空段、. 或 .."
    response, _ = await _run(FakeRun(stdout=reply))
    assert response.error_code == "RUNNER_ERROR"


async def test_deadline_leaves_time_to_unpack(monkeypatch: pytest.MonkeyPatch) -> None:
    """带包的执行多给一段：解包、打快照的时间不算在用户代码的超时里。"""
    monkeypatch.setattr(execution, "PAYLOAD_ALLOWANCE_S", 30.0)
    late = FakeRun(stdout=script_reply(), delay_s=0.4)
    response, _ = await _run(late, **script_fields(PACKAGE), limits=LIMITS)
    assert response.status == SUCCEEDED
    monkeypatch.setattr(execution, "PAYLOAD_ALLOWANCE_S", 0.0)
    response, _ = await _run(FakeRun(hang=True), **script_fields(PACKAGE), limits=LIMITS)
    assert response.error_code == "TIMEOUT"
    response, _ = await _run(FakeRun(hang=True), limits=LIMITS)
    assert response.error_code == "TIMEOUT"
