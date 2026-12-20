"""FastAPI 请求/响应多协议协商辅助函数（无缝兼容 JSON 与 Protobuf）。"""

from __future__ import annotations

from typing import Any

from fastapi import Request, Response

from app.core.transport.codecs import CodecRegistry, default_codec_registry


async def decode_request_body[T](
    request: Request,
    target_type: type[T],
    *,
    registry: CodecRegistry = default_codec_registry,
) -> T:
    """按请求 Content-Type 自动选择编解码器解析请求体（支持 JSON 与 Protobuf）。"""
    codec = registry.resolve_content_type(request.headers.get("content-type"))
    raw = await request.body()
    decoded: T = codec.decode(raw, target_type)
    return decoded


def encode_negotiated_response(
    request: Request,
    payload: Any,
    *,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    registry: CodecRegistry = default_codec_registry,
) -> Response:
    """按请求 Accept 头协商响应编码格式（默认 JSON，声明 application/protobuf 时输出二进制帧）。"""
    codec = registry.resolve_accept(request.headers.get("accept"))
    raw = codec.encode(payload)
    merged_headers = {"Vary": "Accept", **(headers or {})}
    return Response(
        content=raw,
        status_code=status_code,
        media_type=codec.media_type,
        headers=merged_headers,
    )
