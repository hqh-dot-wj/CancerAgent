"""多协议传输层（JSON / Protobuf 内容协商）与 .proto 契约编解码单元测试。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from app.core.errors import PROBLEM_MEDIA_TYPE, register_error_handlers
from app.core.transport import (
    JSON_MEDIA_TYPE,
    PROTOBUF_LEGACY_MEDIA_TYPE,
    PROTOBUF_MEDIA_TYPE,
    decode_request_body,
    default_codec_registry,
    encode_negotiated_response,
)
from app.core.transport.generated.executor.v1 import executor_pb2


@pytest.mark.unit
def test_codec_registry_content_negotiation_and_errors() -> None:
    assert (
        default_codec_registry.resolve_accept("application/protobuf").media_type
        == PROTOBUF_MEDIA_TYPE
    )
    assert (
        default_codec_registry.resolve_accept(
            "application/json;q=0.5, application/x-protobuf;q=0.9"
        ).media_type
        == PROTOBUF_MEDIA_TYPE
    )
    assert default_codec_registry.resolve_accept("*/*").media_type == JSON_MEDIA_TYPE

    with pytest.raises(Exception) as exc_406:
        default_codec_registry.resolve_accept("application/xml")
    assert getattr(exc_406.value, "status_code", None) == 406

    with pytest.raises(Exception) as exc_415:
        default_codec_registry.resolve_content_type("application/xml")
    assert getattr(exc_415.value, "status_code", None) == 415


@pytest.mark.unit
def test_dual_protocol_json_and_protobuf_endpoint_roundtrip() -> None:
    app = FastAPI()
    register_error_handlers(app)

    @app.post("/internal/v1/execute")
    async def _execute(request: Request) -> Response:
        req_msg = await decode_request_body(request, executor_pb2.ExecuteToolRequest)
        resp_msg = executor_pb2.ExecuteToolResponse(
            ok=True,
            output_json=req_msg.arguments_json,
            exit_code=0,
            duration_ms=42,
        )
        return encode_negotiated_response(request, resp_msg)

    proto_req = executor_pb2.ExecuteToolRequest(
        request_id="req_1",
        run_id="run_1",
        tool_kind=executor_pb2.TOOL_KIND_FUNCTION,
        package_id="com.example/crm-lookup",
        package_version="1.0.0",
        entry="crm:lookup",
        arguments_json=b'{"customer_id":"C100"}',
        limits=executor_pb2.ExecutionLimits(timeout_seconds=30, memory_mb=256, max_pids=32),
        risk_level=executor_pb2.RISK_LEVEL_L1,
        allowed_domains=["api.crm.example.com"],
    )

    with TestClient(app) as client:
        # 1. 二进制 Protobuf 请求 -> 二进制 Protobuf 响应
        bin_resp = client.post(
            "/internal/v1/execute",
            content=proto_req.SerializeToString(),
            headers={
                "Content-Type": PROTOBUF_MEDIA_TYPE,
                "Accept": PROTOBUF_LEGACY_MEDIA_TYPE,
            },
        )
        assert bin_resp.status_code == 200
        assert bin_resp.headers["content-type"] == PROTOBUF_MEDIA_TYPE
        parsed_proto = executor_pb2.ExecuteToolResponse()
        parsed_proto.ParseFromString(bin_resp.content)
        assert parsed_proto.ok is True
        assert parsed_proto.output_json == b'{"customer_id":"C100"}'
        assert parsed_proto.duration_ms == 42

        # 2. 同一端点无缝支持 JSON 请求 -> JSON 响应
        json_resp = client.post(
            "/internal/v1/execute",
            json={
                "request_id": "req_2",
                "run_id": "run_2",
                "tool_kind": "TOOL_KIND_SKILL",
                "package_id": "com.example/douyin-publisher",
                "package_version": "1.2.0",
                "entry": "skills/douyin-publisher",
            },
            headers={"Accept": JSON_MEDIA_TYPE},
        )
        assert json_resp.status_code == 200
        assert json_resp.headers["content-type"] == JSON_MEDIA_TYPE
        assert json_resp.json()["ok"] is True
        assert json_resp.json()["duration_ms"] == "42"

        # 3. 不支持的 Content-Type 返回标准 RFC 9457 415
        bad = client.post(
            "/internal/v1/execute",
            content=b"<xml/>",
            headers={"Content-Type": "application/xml"},
        )
        assert bad.status_code == 415
        assert bad.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
