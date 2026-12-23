"""executor 侧多协议编解码与内容协商（与 platform 侧共用同一套 .proto 契约）。"""

from __future__ import annotations

import json
from typing import Any, NoReturn

from fastapi import Request, Response
from google.protobuf import json_format
from google.protobuf.message import DecodeError as ProtobufDecodeError
from google.protobuf.message import Message as ProtobufMessage

from app.errors import ExecutorError

JSON_MEDIA_TYPE = "application/json"
PROTOBUF_MEDIA_TYPE = "application/protobuf"
PROTOBUF_MIME_SET = frozenset({PROTOBUF_MEDIA_TYPE, "application/x-protobuf"})
# 标准库 json（orjson 3.13.0 有未修复的越界读写，见 backend/app/core/utils/json_util.py）
_JSON_SEPARATORS = (",", ":")
HTTP_BAD_REQUEST = 400
HTTP_CONTENT_TOO_LARGE = 413
HTTP_UNSUPPORTED_MEDIA_TYPE = 415


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"非标准的 JSON 字面量：{name}")


def wants_protobuf(accept_header: str | None) -> bool:
    if not accept_header:
        return False
    for item in accept_header.split(","):
        mime = item.split(";", 1)[0].strip().lower()
        if mime in PROTOBUF_MIME_SET:
            return True
    return False


def _too_large(max_bytes: int) -> ExecutorError:
    return ExecutorError(
        status_code=HTTP_CONTENT_TOO_LARGE,
        code="REQUEST_BODY_TOO_LARGE",
        title="请求体太大",
        detail=f"请求体不能超过 {max_bytes} 字节",
    )


async def read_body_limited(request: Request, max_bytes: int) -> bytes:
    """按上限读请求体：先看 Content-Length，分块传输时边读边数，超了就 413。"""
    declared = request.headers.get("content-length")
    if declared is not None:
        if not declared.isdigit():
            raise ExecutorError(
                status_code=HTTP_BAD_REQUEST,
                code="INVALID_CONTENT_LENGTH",
                title="Content-Length 不合法",
            )
        if int(declared) > max_bytes:
            raise _too_large(max_bytes)
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise _too_large(max_bytes)
        chunks.append(chunk)
    return b"".join(chunks)


async def decode_proto_request[T: ProtobufMessage](request: Request, message_cls: type[T]) -> T:
    """按 Content-Type 解码来自 platform 的 JSON 或 Protobuf 请求。"""
    return decode_proto_body(request, await request.body(), message_cls)


def decode_proto_body[T: ProtobufMessage](request: Request, raw: bytes, message_cls: type[T]) -> T:
    """按 Content-Type 解码已经读出来的请求体。"""
    content_type = (request.headers.get("content-type") or JSON_MEDIA_TYPE).split(";", 1)[0].strip()
    msg = message_cls()

    if content_type.lower() in PROTOBUF_MIME_SET:
        try:
            msg.ParseFromString(raw)
        except ProtobufDecodeError as exc:
            raise ExecutorError(
                status_code=HTTP_BAD_REQUEST,
                code="INVALID_PROTOBUF_BODY",
                title="Protobuf 请求体解码失败",
                detail=str(exc),
            ) from exc
        return msg

    if content_type.lower() == JSON_MEDIA_TYPE:
        try:
            data = json.loads(raw, parse_constant=_reject_constant)
            json_format.ParseDict(data, msg, ignore_unknown_fields=False)
        except Exception as exc:
            raise ExecutorError(
                status_code=HTTP_BAD_REQUEST,
                code="INVALID_JSON_BODY",
                title="JSON 请求体解析失败",
                detail=str(exc),
            ) from exc
        return msg

    raise ExecutorError(
        status_code=HTTP_UNSUPPORTED_MEDIA_TYPE,
        code="UNSUPPORTED_MEDIA_TYPE",
        title="不支持的传输协议类型",
        detail=f"不支持的 Content-Type: {content_type}",
    )


def encode_proto_response(
    request: Request,
    message: ProtobufMessage,
    *,
    status_code: int = 200,
) -> Response:
    """按 Accept 请求头返回 Protobuf 二进制帧或 JSON 响应。"""
    if wants_protobuf(request.headers.get("accept")):
        return Response(
            content=message.SerializeToString(),
            status_code=status_code,
            media_type=PROTOBUF_MEDIA_TYPE,
            headers={"Vary": "Accept"},
        )

    as_dict: dict[str, Any] = json_format.MessageToDict(
        message,
        preserving_proto_field_name=True,
        always_print_fields_with_no_presence=True,
    )
    body = json.dumps(as_dict, ensure_ascii=False, separators=_JSON_SEPARATORS)
    return Response(
        content=body.encode("utf-8"),
        status_code=status_code,
        media_type=JSON_MEDIA_TYPE,
        headers={"Vary": "Accept"},
    )
