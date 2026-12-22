"""可插拔多协议编解码器注册表（JSON / Protobuf，预留扩展其他二进制协议）。

设计原则：
- 业务模块 service.py 始终只处理纯领域对象，与具体传输协议完全解耦；
- 默认用 `app.core.utils.json_util`（标准库 json）处理 application/json；
- 当内部 RPC（如 platform <-> executor）或客户端显式声明 application/protobuf
  （或 application/x-protobuf）时，无缝切换为 Protobuf 二进制编解码。
"""

from __future__ import annotations

from typing import Any, Protocol, TypeVar

from google.protobuf import json_format
from google.protobuf.message import DecodeError as ProtobufDecodeError
from google.protobuf.message import Message as ProtobufMessage
from pydantic import BaseModel

from app.core.errors import AppError
from app.core.utils.json_util import dumps_bytes, loads

JSON_MEDIA_TYPE = "application/json"
PROTOBUF_MEDIA_TYPE = "application/protobuf"
PROTOBUF_LEGACY_MEDIA_TYPE = "application/x-protobuf"

TMessage = TypeVar("TMessage", bound=ProtobufMessage)


class Codec(Protocol):
    """可插拔传输编解码器协议接口。"""

    @property
    def media_type(self) -> str: ...

    @property
    def aliases(self) -> tuple[str, ...]: ...

    def encode(self, payload: Any) -> bytes: ...

    def decode(self, raw: bytes, target_type: type[Any] | None = None) -> Any: ...


class JsonCodec:
    """JSON 编解码器（兼容 dict、Pydantic BaseModel 与 Protobuf Message）。"""

    media_type = JSON_MEDIA_TYPE
    aliases = ("application/problem+json", "text/json")

    def encode(self, payload: Any) -> bytes:
        if isinstance(payload, ProtobufMessage):
            as_dict = json_format.MessageToDict(
                payload,
                preserving_proto_field_name=True,
                always_print_fields_with_no_presence=True,
            )
            return dumps_bytes(as_dict)
        if isinstance(payload, BaseModel):
            return payload.model_dump_json().encode("utf-8")
        return dumps_bytes(payload)

    def decode(self, raw: bytes, target_type: type[Any] | None = None) -> Any:
        try:
            data = loads(raw)
        except Exception as exc:
            raise AppError(
                status_code=400,
                code="INVALID_JSON_BODY",
                title="JSON 请求体解析失败",
                detail=str(exc),
            ) from exc

        if target_type is None:
            return data
        if issubclass(target_type, BaseModel):
            return target_type.model_validate(data)
        if issubclass(target_type, ProtobufMessage):
            msg = target_type()
            try:
                json_format.ParseDict(data, msg, ignore_unknown_fields=False)
            except json_format.ParseError as exc:
                raise AppError(
                    status_code=422,
                    code="INVALID_PROTO_JSON_BODY",
                    title="Protobuf JSON 载荷校验失败",
                    detail=str(exc),
                ) from exc
            return msg
        return data


class ProtobufCodec:
    """基于官方 protobuf 运行时的二进制编解码器。"""

    media_type = PROTOBUF_MEDIA_TYPE
    aliases = (PROTOBUF_LEGACY_MEDIA_TYPE,)

    def encode(self, payload: Any) -> bytes:
        if isinstance(payload, ProtobufMessage):
            return payload.SerializeToString()
        raise AppError(
            status_code=500,
            code="PROTOBUF_ENCODE_UNSUPPORTED",
            title="当前响应对象不支持 Protobuf 编码",
            detail=f"类型 {type(payload).__name__} 不是 Protobuf Message 实例",
        )

    def decode(self, raw: bytes, target_type: type[Any] | None = None) -> Any:
        if target_type is None or not issubclass(target_type, ProtobufMessage):
            raise AppError(
                status_code=500,
                code="PROTOBUF_TARGET_REQUIRED",
                title="解码 Protobuf 缺少目标 Message 类型",
            )
        msg = target_type()
        try:
            msg.ParseFromString(raw)
        except ProtobufDecodeError as exc:
            raise AppError(
                status_code=400,
                code="INVALID_PROTOBUF_BODY",
                title="Protobuf 二进制请求体解码失败",
                detail=str(exc),
            ) from exc
        return msg


class CodecRegistry:
    """编解码器注册表与 HTTP Content-Type / Accept 协议协商引擎。"""

    def __init__(self, *, default_codec: Codec) -> None:
        self._default = default_codec
        self._by_mime: dict[str, Codec] = {}
        self.register(default_codec)

    def register(self, codec: Codec) -> None:
        for mime in (codec.media_type, *codec.aliases):
            self._by_mime[mime.lower()] = codec

    def resolve_content_type(self, content_type_header: str | None) -> Codec:
        if not content_type_header:
            return self._default
        mime = content_type_header.split(";", 1)[0].strip().lower()
        if not mime:
            return self._default
        codec = self._by_mime.get(mime)
        if codec is None:
            raise AppError(
                status_code=415,
                code="UNSUPPORTED_MEDIA_TYPE",
                title="不支持的请求传输格式",
                detail=f"不支持的 Content-Type: {mime}",
            )
        return codec

    def resolve_accept(self, accept_header: str | None) -> Codec:
        if not accept_header or not accept_header.strip():
            return self._default

        ranked: list[tuple[float, int, str]] = []
        for idx, item in enumerate(accept_header.split(",")):
            parts = [p.strip() for p in item.split(";") if p.strip()]
            if not parts:
                continue
            mime = parts[0].lower()
            quality = 1.0
            for param in parts[1:]:
                if param.startswith("q="):
                    try:
                        quality = float(param[2:])
                    except ValueError:
                        quality = 0.0
            if quality > 0:
                ranked.append((quality, -idx, mime))

        ranked.sort(reverse=True)
        for _q, _neg_idx, mime in ranked:
            if mime in {"*/*", "application/*"}:
                return self._default
            codec = self._by_mime.get(mime)
            if codec is not None:
                return codec

        raise AppError(
            status_code=406,
            code="NOT_ACCEPTABLE",
            title="无法满足客户端指定的响应格式",
            detail=f"Accept 请求头不支持: {accept_header}",
        )


default_codec_registry = CodecRegistry(default_codec=JsonCodec())
default_codec_registry.register(ProtobufCodec())
