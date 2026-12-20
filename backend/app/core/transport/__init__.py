"""可插拔多协议传输与内容协商层（JSON / Protobuf）。"""

from app.core.transport.codecs import (
    JSON_MEDIA_TYPE,
    PROTOBUF_LEGACY_MEDIA_TYPE,
    PROTOBUF_MEDIA_TYPE,
    Codec,
    CodecRegistry,
    JsonCodec,
    ProtobufCodec,
    default_codec_registry,
)
from app.core.transport.negotiation import decode_request_body, encode_negotiated_response

__all__ = [
    "JSON_MEDIA_TYPE",
    "PROTOBUF_LEGACY_MEDIA_TYPE",
    "PROTOBUF_MEDIA_TYPE",
    "Codec",
    "CodecRegistry",
    "JsonCodec",
    "ProtobufCodec",
    "decode_request_body",
    "default_codec_registry",
    "encode_negotiated_response",
]
