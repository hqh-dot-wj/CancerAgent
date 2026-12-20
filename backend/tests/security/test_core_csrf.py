"""CSRF 中间件（app.core.csrf.CSRFMiddleware）：来源头组合、豁免路径、安全方法、透传。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from app.core.csrf import CSRFMiddleware, normalize_origin
from app.core.errors import PROBLEM_MEDIA_TYPE
from app.core.middleware import RequestContextMiddleware

ALLOWED = ["http://localhost:5173", "HTTPS://Admin.Example.com/", "null", "*"]
API = "/api/admin/v1/things"
XRW = {"X-Requested-With": "fetch"}
ALL_METHODS = ["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"]


def _build_app() -> FastAPI:
    app = FastAPI()

    @app.api_route(API, methods=ALL_METHODS)
    async def things() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/open/v1/hooks")
    async def open_hook() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/webhooks/payment")
    async def outside_api() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/runs/stream")
    async def stream() -> StreamingResponse:
        async def events() -> AsyncIterator[bytes]:
            for i in range(3):
                yield f"data: {i}\n\n".encode()

        return StreamingResponse(events(), media_type="text/event-stream")

    @app.websocket("/api/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text(await websocket.receive_text())
        await websocket.close()

    # 后加的在外层：RequestContextMiddleware 先设置 request_id，CSRF 在内层读取
    app.add_middleware(CSRFMiddleware, allowed_origins=ALLOWED)
    app.add_middleware(RequestContextMiddleware)
    return app


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(_build_app())  # Host 为 testserver，自身 origin 为 http://testserver


def _assert_rejected(response: Any) -> dict[str, Any]:
    assert response.status_code == 403
    assert response.headers["content-type"] == PROBLEM_MEDIA_TYPE
    body: dict[str, Any] = response.json()
    assert body["code"] == "CSRF_REJECTED"
    assert body["title"] == "请求来源校验失败"
    assert body["status"] == 403
    assert body["request_id"] == response.headers["x-request-id"]
    return body


# ---------------------------------------------------------------- 方法与路径


@pytest.mark.security
@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_safe_methods_pass_without_headers(client: TestClient, method: str) -> None:
    headers = {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"}
    assert client.request(method, API, headers=headers).status_code == 200


@pytest.mark.security
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_unsafe_methods_require_x_requested_with(client: TestClient, method: str) -> None:
    body = _assert_rejected(client.request(method, API))
    assert body["detail"] == "缺少 X-Requested-With 请求头"
    assert body["instance"] == API
    assert client.request(method, API, headers=XRW).status_code == 200


@pytest.mark.security
@pytest.mark.parametrize("value", ["", "   "])
def test_blank_x_requested_with_is_rejected(client: TestClient, value: str) -> None:
    _assert_rejected(client.post(API, headers={"X-Requested-With": value}))


@pytest.mark.security
@pytest.mark.parametrize("path", ["/api/open/v1/hooks", "/webhooks/payment"])
def test_exempt_and_unprotected_paths_skip_checks(client: TestClient, path: str) -> None:
    headers = {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"}
    assert client.post(path, headers=headers).status_code == 200


# ---------------------------------------------------------------- Fetch Metadata


@pytest.mark.security
def test_same_origin_fetch_metadata_passes(client: TestClient) -> None:
    headers = {**XRW, "Sec-Fetch-Site": "same-origin", "Origin": "https://evil.example"}
    # Sec-Fetch-Site 优先：存在时不再看 Origin
    assert client.post(API, headers=headers).status_code == 200


@pytest.mark.security
@pytest.mark.parametrize("site", ["cross-site", "same-site", "none", ""])
def test_other_fetch_metadata_is_rejected_even_from_allowed_origin(
    client: TestClient, site: str
) -> None:
    headers = {**XRW, "Sec-Fetch-Site": site, "Origin": "http://localhost:5173"}
    body = _assert_rejected(client.post(API, headers=headers))
    assert body["detail"] == "不接受跨站发起的请求"


# ---------------------------------------------------------------- Origin（老浏览器）


@pytest.mark.security
@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:5173",
        "https://admin.example.com",  # 允许列表里写的是大写加尾斜杠
        "https://admin.example.com:443",  # 默认端口
        "http://testserver",  # 请求自身的 origin
        "HTTP://TESTSERVER:80",
    ],
)
def test_allowed_or_own_origin_passes(client: TestClient, origin: str) -> None:
    assert client.post(API, headers={**XRW, "Origin": origin}).status_code == 200


@pytest.mark.security
@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "http://localhost:5174",
        "https://admin.example.com.evil.example",
        "https://testserver",  # scheme 不同就不是同一个 origin
        "null",  # 写进允许列表也不生效
        "*",
        "",
    ],
)
def test_foreign_origin_is_rejected(client: TestClient, origin: str) -> None:
    body = _assert_rejected(client.post(API, headers={**XRW, "Origin": origin}))
    assert body["detail"] == "请求来源不在允许列表中"


@pytest.mark.security
def test_no_source_headers_only_needs_x_requested_with(client: TestClient) -> None:
    # 非浏览器客户端没有 Sec-Fetch-Site 也没有 Origin
    assert client.post(API, headers=XRW).status_code == 200


@pytest.mark.security
def test_rejection_echoes_safe_request_id(client: TestClient) -> None:
    response = client.post(API, headers={"X-Request-ID": "req-csrf-001"})
    assert _assert_rejected(response)["request_id"] == "req-csrf-001"


# ---------------------------------------------------------------- 透传：SSE 与 websocket


@pytest.mark.security
def test_streaming_response_passes_through(client: TestClient) -> None:
    with client.stream("POST", "/api/runs/stream", headers=XRW) as response:
        assert response.status_code == 200
        assert list(response.iter_lines()) == ["data: 0", "", "data: 1", "", "data: 2", ""]


@pytest.mark.security
def test_websocket_is_not_affected(client: TestClient) -> None:
    with client.websocket_connect("/api/ws", headers={"Origin": "https://evil.example"}) as ws:
        ws.send_text("ping")
        assert ws.receive_text() == "ping"


# ---------------------------------------------------------------- 直接调用 ASGI


def _scope(method: str, path: str, headers: list[tuple[bytes, bytes]], **extra: Any) -> Scope:
    scope: Scope = {
        "type": "http",
        "method": method,
        "path": path,
        "root_path": "",
        "scheme": "http",
        "headers": headers,
        "query_string": b"",
    }
    scope.update(extra)
    return scope


async def _receive() -> Message:
    return {"type": "http.request", "body": b"", "more_body": False}


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[Scope, Receive, Send]] = []
        self.sent: list[Message] = []

    async def app(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.calls.append((scope, receive, send))

    async def send(self, message: Message) -> None:
        self.sent.append(message)


@pytest.mark.security
async def test_allowed_request_gets_original_receive_and_send() -> None:
    recorder = _Recorder()
    middleware = CSRFMiddleware(recorder.app, allowed_origins=[])
    scope = _scope("POST", "/api/x", [(b"x-requested-with", b"fetch")])

    await middleware(scope, _receive, recorder.send)
    # 不包装 receive / send：响应不被缓冲，流式输出与断线信号原样传递
    assert recorder.calls == [(scope, _receive, recorder.send)]


@pytest.mark.security
async def test_rejected_request_never_reaches_app() -> None:
    recorder = _Recorder()
    middleware = CSRFMiddleware(recorder.app, allowed_origins=[])
    await middleware(_scope("DELETE", "/api/x", []), _receive, recorder.send)

    assert recorder.calls == []
    assert recorder.sent[0]["status"] == 403


@pytest.mark.security
async def test_duplicate_fetch_metadata_headers_are_rejected() -> None:
    recorder = _Recorder()
    middleware = CSRFMiddleware(recorder.app, allowed_origins=[])
    headers = [
        (b"sec-fetch-site", b"same-origin"),
        (b"sec-fetch-site", b"cross-site"),
        (b"x-requested-with", b"fetch"),
    ]
    await middleware(_scope("POST", "/api/x", headers), _receive, recorder.send)
    assert recorder.calls == []


@pytest.mark.security
async def test_root_path_is_stripped_before_matching() -> None:
    recorder = _Recorder()
    middleware = CSRFMiddleware(recorder.app, allowed_origins=[])
    mounted = _scope("POST", "/backend/api/x", [], root_path="/backend")
    await middleware(mounted, _receive, recorder.send)
    assert recorder.calls == []  # 挂载在子路径下仍受保护

    exempt = _scope("POST", "/backend/api/open/x", [], root_path="/backend")
    await middleware(exempt, _receive, recorder.send)
    assert len(recorder.calls) == 1


@pytest.mark.security
async def test_custom_prefixes() -> None:
    recorder = _Recorder()
    middleware = CSRFMiddleware(
        recorder.app,
        allowed_origins=[],
        protected_prefix="/rpc/",
        exempt_prefixes=("/rpc/public/", "/rpc/hooks/"),
    )
    for path in ("/api/x", "/rpc/public/x", "/rpc/hooks/x"):
        await middleware(_scope("POST", path, []), _receive, recorder.send)
    assert len(recorder.calls) == 3
    await middleware(_scope("POST", "/rpc/x", []), _receive, recorder.send)
    assert len(recorder.calls) == 3


@pytest.mark.security
async def test_misconfigured_string_or_blank_prefixes_do_not_fail_open() -> None:
    recorder = _Recorder()
    # 单个字符串若被当成可迭代对象拆开，"/" 会成为豁免前缀；空前缀会豁免一切
    single = CSRFMiddleware(
        recorder.app, allowed_origins="http://localhost:5173", exempt_prefixes="/api/open/"
    )
    blank = CSRFMiddleware(recorder.app, allowed_origins=[" ", ""], exempt_prefixes=("", "  "))
    for middleware in (single, blank):
        await middleware(_scope("POST", "/api/x", []), _receive, recorder.send)
    assert recorder.calls == []

    from_allowed = [(b"origin", b"http://localhost:5173"), (b"x-requested-with", b"fetch")]
    await single(_scope("POST", "/api/x", from_allowed), _receive, recorder.send)
    await single(_scope("POST", "/api/open/x", []), _receive, recorder.send)
    assert len(recorder.calls) == 2


@pytest.mark.security
async def test_lifespan_and_websocket_scopes_pass_through() -> None:
    recorder = _Recorder()
    middleware = CSRFMiddleware(recorder.app, allowed_origins=[])
    for scope in ({"type": "lifespan"}, {"type": "websocket", "path": "/api/ws", "headers": []}):
        await middleware(scope, _receive, recorder.send)
    assert len(recorder.calls) == 2


@pytest.mark.security
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("HTTPS://Admin.Example.com/", "https://admin.example.com"),
        ("https://admin.example.com:443", "https://admin.example.com"),
        ("http://localhost:80", "http://localhost"),
        ("http://localhost:8080", "http://localhost:8080"),
        ("https://example.com:80", "https://example.com:80"),
        ("http://[::1]:80", "http://[::1]"),
        (" null ", "null"),
    ],
)
def test_normalize_origin(raw: str, expected: str) -> None:
    assert normalize_origin(raw) == expected
