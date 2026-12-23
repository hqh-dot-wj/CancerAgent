"""executor 探针、双协议（JSON / Protobuf）协商、中间件与 RFC 9457 异常底座测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.errors import PROBLEM_MEDIA_TYPE, ExecutorError
from app.generated.executor.v1 import executor_pb2
from app.main import create_app
from app.transport import PROTOBUF_MEDIA_TYPE
from tests.support import PINNED_RELEASE, fake_runsc_version, make_settings


def test_executor_probes_dual_protocol_and_request_id() -> None:
    # 假驱动、runsc 模式：lifespan 不碰真的 Docker，自检能过，/readyz 是 200
    settings = make_settings(sandbox_runtime="runsc", runsc_min_release=PINNED_RELEASE)
    app = create_app(settings=settings, read_version=fake_runsc_version)

    @app.get("/_test/error")
    async def _err() -> None:
        raise ExecutorError(status_code=403, code="MTLS_REQUIRED", title="缺少有效 mTLS 客户端证书")

    with TestClient(app) as client:
        # 1. 默认 JSON 响应
        for path in ("/livez", "/healthz", "/readyz"):
            resp = client.get(path, headers={"X-Request-ID": "exec-req-1"})
            assert resp.status_code == 200
            assert resp.headers["x-request-id"] == "exec-req-1"
            assert resp.headers["content-type"].startswith("application/json")
            assert resp.json()["service"] == "agent-platform-executor"

        # 2. 携带 Accept: application/protobuf 返回二进制 Protobuf 帧
        pb_resp = client.get(
            "/healthz",
            headers={"Accept": PROTOBUF_MEDIA_TYPE, "X-Request-ID": "exec-pb-1"},
        )
        assert pb_resp.status_code == 200
        assert pb_resp.headers["content-type"] == PROTOBUF_MEDIA_TYPE
        msg = executor_pb2.HealthCheckResponse()
        msg.ParseFromString(pb_resp.content)
        assert msg.status == "ok"
        assert msg.service == "agent-platform-executor"
        assert msg.runtime == "runsc"

        # 3. 错误响应严格遵循 RFC 9457
        err = client.get("/_test/error", headers={"X-Request-ID": "exec-err-1"})
        assert err.status_code == 403
        assert err.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        assert err.json()["code"] == "MTLS_REQUIRED"
        assert err.json()["request_id"] == "exec-err-1"
