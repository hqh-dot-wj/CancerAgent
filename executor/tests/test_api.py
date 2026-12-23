"""POST /v1/executions（4.2）和 /readyz：协议、请求体上限、422、503、平台断开。"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.protobuf import json_format
from starlette.types import Message

from app.api import REQUEST_BODY_MAX_BYTES
from app.errors import PROBLEM_MEDIA_TYPE
from app.generated.executor.v1 import executor_pb2
from app.main import create_app
from app.sandbox.fake import FakeDriver, FakeRun
from app.service import ExecutorService
from app.transport import PROTOBUF_MEDIA_TYPE
from tests.support import make_request, make_settings

PROTOBUF_HEADERS = {"Content-Type": PROTOBUF_MEDIA_TYPE, "Accept": PROTOBUF_MEDIA_TYPE}
READY_WAIT_S = 5.0


def _app(driver: FakeDriver | None = None, **overrides: Any) -> FastAPI:
    return create_app(settings=make_settings(**overrides), driver=driver, kill_grace_s=0.05)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(_app()) as item:
        yield item


def _post(client: TestClient, body: bytes, **headers: str) -> Any:
    return client.post("/v1/executions", content=body, headers={**PROTOBUF_HEADERS, **headers})


def test_protobuf_round_trip(client: TestClient) -> None:
    resp = _post(client, make_request().SerializeToString())
    assert resp.status_code == 200
    assert resp.headers["content-type"] == PROTOBUF_MEDIA_TYPE
    message = executor_pb2.ExecuteResponse.FromString(resp.content)
    assert message.status == executor_pb2.EXECUTION_STATUS_SUCCEEDED
    assert message.output_json == b"{}"


def test_execution_failures_are_still_200(client: TestClient) -> None:
    body = make_request(isolation=executor_pb2.ISOLATION_MICROVM).SerializeToString()
    resp = _post(client, body)
    assert resp.status_code == 200
    message = executor_pb2.ExecuteResponse.FromString(resp.content)
    assert message.error_code == "ISOLATION_UNAVAILABLE"


def test_json_is_accepted_for_debugging(client: TestClient) -> None:
    resp = client.post(
        "/v1/executions",
        content=json_format.MessageToJson(make_request()),
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "EXECUTION_STATUS_SUCCEEDED"


def test_body_over_one_mib_is_413(client: TestClient) -> None:
    resp = _post(client, b"\x00" * (REQUEST_BODY_MAX_BYTES + 1))
    assert resp.status_code == 413
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert resp.json()["code"] == "REQUEST_BODY_TOO_LARGE"


def test_streamed_body_over_one_mib_is_413(client: TestClient) -> None:
    chunk = b"\x00" * (REQUEST_BODY_MAX_BYTES // 2 + 1)
    resp = client.post("/v1/executions", content=iter([chunk, chunk]), headers=PROTOBUF_HEADERS)
    assert resp.status_code == 413


def test_bad_bodies_are_400_and_415(client: TestClient) -> None:
    assert _post(client, b"\xff\xff\xff").json()["code"] == "INVALID_PROTOBUF_BODY"
    resp = _post(client, b"x", **{"Content-Type": "text/plain"})
    assert resp.status_code == 415


def test_invalid_request_is_422_problem(client: TestClient) -> None:
    resp = _post(client, make_request(source="").SerializeToString())
    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert resp.json()["code"] == "EXECUTION_REQUEST_INVALID"


def test_not_ready_is_503_and_readyz_lists_problems() -> None:
    with TestClient(_app(runtime_image="")) as client:
        ready = client.get("/readyz")
        assert ready.status_code == 503
        assert ready.json()["status"] == "not_ready"
        assert ready.json()["problems"] == ["没有配置运行镜像（EXECUTOR_RUNTIME_IMAGE）"]
        resp = _post(client, make_request().SerializeToString())
        assert resp.status_code == 503
        assert resp.json()["code"] == "EXECUTOR_NOT_READY"


def test_readyz_reports_idle_count_per_pool(client: TestClient) -> None:
    service: ExecutorService = client.app.state.service
    pools = service.pools
    assert pools is not None
    client.portal.call(pools.settle)
    body = client.get("/readyz").json()
    assert body["status"] == "ready"
    assert body["runtime"] == "runc"
    assert body["pools"] == [{"key": "runc/256", "idle": 2}, {"key": "runc/512", "idle": 2}]


# ------------------------------------------------------------------ 直接调 ASGI


def _scope(body: bytes, headers: list[tuple[bytes, bytes]] | None = None) -> dict[str, Any]:
    base = [
        (b"content-type", PROTOBUF_MEDIA_TYPE.encode()),
        (b"content-length", str(len(body)).encode()),
    ]
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/executions",
        "raw_path": b"/v1/executions",
        "query_string": b"",
        "root_path": "",
        "headers": headers if headers is not None else base,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8001),
    }


async def test_platform_disconnect_cancels_and_removes_the_container() -> None:
    driver = FakeDriver(behavior=lambda _: FakeRun(hang=True))
    app = _app(driver, warm_pool_size=0)
    body = make_request(
        limits=executor_pb2.ExecutionLimits(timeout_ms=30_000, memory_mb=256)
    ).SerializeToString()
    disconnected = asyncio.Event()
    delivered = False
    sent: list[Message] = []

    async def receive() -> Message:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    async with app.router.lifespan_context(app):
        call = asyncio.create_task(app(_scope(body), receive, send))
        await driver.until(lambda: len(driver.requests) == 1)
        container_id = next(iter(driver.containers))
        disconnected.set()
        async with asyncio.timeout(READY_WAIT_S):
            await call
        await driver.until(lambda: container_id not in driver.containers)
    assert sent[0]["status"] == 499


async def test_malformed_content_length_is_400() -> None:
    app = _app(FakeDriver(), warm_pool_size=0)
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    headers = [(b"content-type", PROTOBUF_MEDIA_TYPE.encode()), (b"content-length", b"12x")]
    async with app.router.lifespan_context(app):
        await app(_scope(b"", headers), receive, send)
    assert sent[0]["status"] == 400
    assert b"INVALID_CONTENT_LENGTH" in sent[1]["body"]
