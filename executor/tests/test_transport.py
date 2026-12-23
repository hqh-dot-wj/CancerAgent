"""JSON 请求解码与响应编码（标准库 json）：紧凑格式、中文原样输出、拒绝非标准 JSON。"""

from __future__ import annotations

from fastapi import Request, Response
from fastapi.testclient import TestClient

from app.generated.executor.v1 import executor_pb2
from app.main import create_app
from app.transport import decode_proto_request, encode_proto_response
from tests.support import make_settings


def _client() -> TestClient:
    app = create_app(settings=make_settings())

    @app.post("/_test/echo")
    async def _echo(request: Request) -> Response:
        msg = await decode_proto_request(request, executor_pb2.HealthCheckResponse)
        return encode_proto_response(request, msg)

    return TestClient(app)


def test_json_round_trip_is_compact_and_keeps_non_ascii() -> None:
    with _client() as client:
        resp = client.post(
            "/_test/echo",
            content='{"status": "正常", "service": "svc"}'.encode(),
            headers={"Content-Type": "application/json"},
        )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    assert '"status":"正常","service":"svc"'.encode() in resp.content
    assert resp.json()["status"] == "正常"


def test_json_request_rejects_nan_literal_and_invalid_utf8() -> None:
    with _client() as client:
        for body in (b'{"status": NaN}', b"\xff"):
            resp = client.post(
                "/_test/echo", content=body, headers={"Content-Type": "application/json"}
            )
            assert resp.status_code == 400
            assert resp.json()["code"] == "INVALID_JSON_BODY"
