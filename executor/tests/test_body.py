"""执行请求体的读取（store-v1.md 8.1）：两档上限、限时，以及同时占着内存的大请求数。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import Message

from app import api, body
from app.api import BUNDLE_BODY_MAX_BYTES, REQUEST_BODY_MAX_BYTES
from app.config import ExecutorSettings
from app.execution import ConcurrencyGate, SandboxBusy
from app.generated.executor.v1 import executor_pb2
from app.main import create_app
from app.plan import ExecutionPlan
from app.sandbox.driver import DriverError, JsonObject
from app.sandbox.fake import FakeDriver, FakeRun, default_behavior, script_reply
from app.service import ExecutorService
from app.transport import PROTOBUF_MEDIA_TYPE
from app.validation import validate_request
from tests.package_support import noise, script_fields
from tests.support import make_request, make_settings

HEADERS = {"Content-Type": PROTOBUF_MEDIA_TYPE, "Accept": PROTOBUF_MEDIA_TYPE}
WAIT_S = 5.0
SUCCEEDED = executor_pb2.EXECUTION_STATUS_SUCCEEDED


def _app(driver: FakeDriver, **overrides: Any) -> FastAPI:
    settings = make_settings(warm_pool_size=0, **overrides)
    return create_app(settings=settings, driver=driver, kill_grace_s=0.05)


@pytest.fixture
def driver() -> FakeDriver:
    return FakeDriver()


@pytest.fixture
def client(driver: FakeDriver) -> Iterator[TestClient]:
    with TestClient(_app(driver)) as item:
        yield item


def _large(size: int = 2 * REQUEST_BODY_MAX_BYTES, **fields: Any) -> bytes:
    return make_request(**script_fields(noise(size), **fields)).SerializeToString()


def _post(client: TestClient, content: Any) -> Any:
    return client.post("/v1/executions", content=content, headers=HEADERS)


# ---------------------------------------------------------------- 大小


def test_packages_and_workspaces_may_exceed_one_mib(client: TestClient, driver: FakeDriver) -> None:
    package, workspace = noise(8 * 1024 * 1024), noise(16 * 1024 * 1024, b"w")
    message = make_request(**script_fields(package, workspace=workspace))
    resp = _post(client, message.SerializeToString())
    assert resp.status_code == 200
    assert executor_pb2.ExecuteResponse.FromString(resp.content).status == SUCCEEDED
    assert driver.blocks == [package + workspace]


def test_streamed_large_body(client: TestClient, driver: FakeDriver) -> None:
    raw = _large()
    pieces = (raw[start : start + 100_000] for start in range(0, len(raw), 100_000))
    assert _post(client, pieces).status_code == 200
    assert len(driver.requests) == 1


def test_one_mib_still_applies_without_a_package(client: TestClient) -> None:
    """能解析、但没带包：还是 413，不因为收得下就放行。"""
    raw = make_request(source="x" * REQUEST_BODY_MAX_BYTES).SerializeToString()
    resp = _post(client, raw)
    assert (resp.status_code, resp.json()["code"]) == (413, "REQUEST_BODY_TOO_LARGE")
    assert str(REQUEST_BODY_MAX_BYTES) in resp.json()["detail"]


def test_exactly_one_mib_is_read_without_a_slot(client: TestClient) -> None:
    resp = _post(client, b"\x00" * REQUEST_BODY_MAX_BYTES)
    assert (resp.status_code, resp.json()["code"]) == (400, "INVALID_PROTOBUF_BODY")


@pytest.mark.parametrize("streamed", [False, True])
def test_thirty_two_mib_is_the_most(client: TestClient, streamed: bool) -> None:
    raw = bytes(BUNDLE_BODY_MAX_BYTES + 1)
    half = len(raw) // 2
    resp = _post(client, iter([raw[:half], raw[half:]]) if streamed else raw)
    assert resp.status_code == 413
    assert str(BUNDLE_BODY_MAX_BYTES) in resp.json()["detail"]


def test_large_body_of_another_type_is_415(client: TestClient) -> None:
    resp = client.post("/v1/executions", content=_large(), headers={"Content-Type": "text/plain"})
    assert resp.status_code == 415


# ---------------------------------------------------------------- 名额和限时


class _Upload:
    """直接调 ASGI 的一次请求：请求体由测试一段一段地送。"""

    def __init__(self, app: FastAPI, total: int) -> None:
        self._app = app
        self._total = total
        self.queue: asyncio.Queue[Message] = asyncio.Queue()
        self.reading = asyncio.Event()  # 服务端来要请求体了
        self.sent: list[Message] = []

    async def _receive(self) -> Message:
        self.reading.set()
        return await self.queue.get()

    async def _send(self, message: Message) -> None:
        self.sent.append(message)

    async def run(self) -> None:
        headers = [
            (b"content-type", PROTOBUF_MEDIA_TYPE.encode()),
            (b"accept", PROTOBUF_MEDIA_TYPE.encode()),
            (b"content-length", str(self._total).encode()),
        ]
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/v1/executions",
            "raw_path": b"/v1/executions",
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8001),
        }
        await self._app(scope, self._receive, self._send)

    def feed(self, data: bytes, *, more: bool) -> None:
        self.queue.put_nowait({"type": "http.request", "body": data, "more_body": more})

    @property
    def status(self) -> int:
        return int(self.sent[0]["status"])

    @property
    def response(self) -> executor_pb2.ExecuteResponse:
        return executor_pb2.ExecuteResponse.FromString(self.sent[1]["body"])


@asynccontextmanager
async def _running(app: FastAPI) -> AsyncIterator[ExecutorService]:
    async with app.router.lifespan_context(app), asyncio.timeout(WAIT_S):
        yield app.state.service


async def _send(app: FastAPI, raw: bytes) -> _Upload:
    """整个请求体一次送到，等到有响应。"""
    upload = _Upload(app, len(raw))
    upload.feed(raw, more=False)
    await upload.run()
    return upload


class _HeldDriver(FakeDriver):
    """hold 以后容器一直建不出来，直到 let_go：执行停在写包之前，被取消时收尾也停在这里。"""

    def __init__(self) -> None:
        super().__init__()
        self._open = asyncio.Event()
        self._open.set()
        self.waiting = 0

    def hold(self) -> None:
        self._open.clear()

    def let_go(self) -> None:
        self._open.set()

    async def create(self, config: JsonObject) -> str:
        self.waiting += 1
        self.changed()
        try:
            await self._open.wait()
        except asyncio.CancelledError:
            await self._open.wait()
            raise
        finally:
            self.waiting -= 1
        return await super().create(config)


async def test_only_a_few_large_bodies_are_read_at_once(driver: FakeDriver) -> None:
    """名额占满时，后来的大请求是 SANDBOX_BUSY，不读它的请求体；小请求照常。"""
    raw = _large()
    app = _app(driver, max_large_bodies=1, queue_wait_ms=50)
    async with _running(app):
        first, second = _Upload(app, len(raw)), _Upload(app, len(raw))
        holding = asyncio.create_task(first.run())
        first.feed(raw[:100], more=True)
        await first.reading.wait()
        await second.run()
        assert (second.status, second.response.error_code) == (200, "SANDBOX_BUSY")
        assert second.reading.is_set() is False

        plain = make_request().SerializeToString()
        small = _Upload(app, len(plain))
        small.feed(plain, more=False)
        await small.run()
        assert small.response.status == SUCCEEDED

        first.feed(raw[100:], more=False)
        await holding
        assert first.response.status == SUCCEEDED
        third = _Upload(app, len(raw))
        third.feed(raw, more=False)
        await third.run()
        assert third.response.status == SUCCEEDED


async def test_slow_large_body_gives_its_slot_back(
    driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(body, "LARGE_BODY_READ_TIMEOUT_S", 0.05)
    raw = _large()
    app = _app(driver, max_large_bodies=1, queue_wait_ms=50)
    async with _running(app):
        slow = _Upload(app, len(raw))
        slow.feed(raw[:100], more=True)
        await slow.run()
        assert slow.status == 408
        assert b"REQUEST_BODY_TIMEOUT" in slow.sent[1]["body"]
        after = _Upload(app, len(raw))
        after.feed(raw, more=False)
        await after.run()
        assert after.response.status == SUCCEEDED


async def test_disconnect_while_uploading(
    driver: FakeDriver, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    app = _app(driver, max_large_bodies=1)
    async with _running(app):
        upload = _Upload(app, 2 * REQUEST_BODY_MAX_BYTES)
        upload.feed(b"x" * 100, more=True)
        upload.queue.put_nowait({"type": "http.disconnect"})
        await upload.run()
        assert upload.status == 499
        assert driver.requests == []
        assert (await _send(app, _large())).response.status == SUCCEEDED
    assert "unhandled" not in caplog.text


# ---------------------------------------------------------------- 名额占到包写进沙箱


async def test_packages_waiting_for_a_sandbox_keep_their_slots() -> None:
    """读完、解析完，包还占着内存：要等写进沙箱才还名额，在那之前后来的大请求是 SANDBOX_BUSY。"""
    driver = _HeldDriver()
    raw = _large()
    app = _app(driver, max_large_bodies=2, queue_wait_ms=50)
    async with _running(app):
        driver.hold()
        held = [asyncio.create_task(_send(app, raw)) for _ in range(2)]
        await driver.until(lambda: driver.waiting == 2)
        assert (await _send(app, raw)).response.error_code == "SANDBOX_BUSY"
        driver.let_go()
        for task in held:
            assert (await task).response.status == SUCCEEDED


async def test_running_code_does_not_keep_a_slot() -> None:
    """包写进沙箱以后，这边就放掉了：代码跑多久都不占名额。"""
    runs = iter([FakeRun(stdout=script_reply(), hang=True), FakeRun(stdout=script_reply())])
    driver = FakeDriver(behavior=lambda _: next(runs))
    raw = _large()
    app = _app(driver, max_large_bodies=1, queue_wait_ms=50)
    async with _running(app):
        first = asyncio.create_task(_send(app, raw))
        await driver.until(lambda: len(driver.requests) == 1)
        assert (await _send(app, raw)).response.status == SUCCEEDED
        assert not first.done()
        driver.exit_container(driver.running()[0].id)
        assert (await first).response.status == SUCCEEDED


@pytest.mark.parametrize(
    ("raw", "status", "code"),
    [
        (_large(package_sha256="0" * 64), 200, b"PACKAGE_INVALID"),
        (_large(script="../run.py"), 422, b"EXECUTION_REQUEST_INVALID"),
        (make_request(source="x" * REQUEST_BODY_MAX_BYTES).SerializeToString(), 413, b"TOO_LARGE"),
        (b"\xff" * 2 * REQUEST_BODY_MAX_BYTES, 413, b"TOO_LARGE"),
    ],
    ids=["digest", "script-path", "no-package", "garbage"],
)
async def test_refused_requests_give_their_slot_back(
    driver: FakeDriver, raw: bytes, status: int, code: bytes
) -> None:
    app = _app(driver, max_large_bodies=1, queue_wait_ms=50)
    async with _running(app):
        refused = await _send(app, raw)
        assert refused.status == status
        assert code in refused.sent[1]["body"]
        assert (await _send(app, _large())).response.status == SUCCEEDED


@pytest.mark.parametrize("operation", ["create", "attach", "write"])
async def test_sandbox_failures_give_the_slot_back(driver: FakeDriver, operation: str) -> None:
    raw = _large()
    app = _app(driver, max_large_bodies=1, queue_wait_ms=50)
    async with _running(app):
        driver.fail[operation] = DriverError(operation, "boom")
        assert (await _send(app, raw)).response.error_code == "SANDBOX_ERROR"
        driver.fail.clear()
        assert (await _send(app, raw)).response.status == SUCCEEDED


async def test_no_turn_to_run_gives_the_slot_back() -> None:
    """拿到了大请求的名额，等执行名额等到超时。"""
    driver = FakeDriver(
        behavior=lambda request: (
            FakeRun(hang=True) if request["kind"] == "code" else default_behavior(request)
        )
    )
    app = _app(driver, max_concurrency=1, max_large_bodies=1, queue_wait_ms=50)
    async with _running(app):
        plain = asyncio.create_task(_send(app, make_request().SerializeToString()))
        await driver.until(lambda: len(driver.requests) == 1)
        assert (await _send(app, _large())).response.error_code == "SANDBOX_BUSY"
        driver.exit_container(driver.running()[0].id)
        await plain
        assert (await _send(app, _large())).response.status == SUCCEEDED


async def test_unexpected_errors_give_the_slot_back(
    driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _broken(*_args: object) -> ExecutionPlan:
        raise RuntimeError("boom")

    raw = _large()
    app = _app(driver, max_large_bodies=1, queue_wait_ms=50)
    async with _running(app):
        with monkeypatch.context() as patched:
            patched.setattr(api, "validate_request", _broken)
            with pytest.raises(RuntimeError, match="boom"):
                await _send(app, raw)
        assert (await _send(app, raw)).response.status == SUCCEEDED


@pytest.mark.parametrize("ending", ["disconnected", "cancelled"])
async def test_an_abandoned_execution_drops_its_package_at_once(
    monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """平台断开、请求被取消时，执行可能还在后台收尾：包不等它，名额跟着还。"""
    plans: list[ExecutionPlan] = []

    def _record(message: executor_pb2.ExecuteRequest, settings: ExecutorSettings) -> ExecutionPlan:
        plans.append(validate_request(message, settings))
        return plans[-1]

    monkeypatch.setattr(api, "validate_request", _record)
    driver = _HeldDriver()
    raw = _large()
    app = _app(driver, max_large_bodies=1, queue_wait_ms=50)
    async with _running(app):
        driver.hold()
        upload = _Upload(app, len(raw))
        upload.feed(raw, more=False)
        running = asyncio.create_task(upload.run())
        await driver.until(lambda: driver.waiting == 1)
        if ending == "disconnected":
            upload.queue.put_nowait({"type": "http.disconnect"})
            await running
            assert upload.status == 499
        else:
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        assert driver.waiting == 1  # 还没收完尾
        payload = plans[0].payload
        assert payload is not None
        assert (payload.package, payload.workspace) == (b"", b"")
        after = asyncio.create_task(_send(app, raw))
        await driver.until(lambda: driver.waiting == 2)
        driver.let_go()
        assert (await after).response.status == SUCCEEDED


async def test_a_lease_gives_its_slot_back_once() -> None:
    gate = ConcurrencyGate(1, 0.01)
    with gate.lease() as unused:
        unused.release()  # 没占着，还了也不多出名额
    with gate.lease() as first:
        await first.acquire()
        first.release()
        first.release()
    with gate.lease() as second, gate.lease() as third:
        await second.acquire()
        with pytest.raises(SandboxBusy):
            await third.acquire()
