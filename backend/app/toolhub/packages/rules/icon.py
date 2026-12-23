"""图标（docs/design/store-v1.md 3.1）：正方形的 PNG。

顺着数据块走一遍：第一块是 IHDR，有图像数据，最后一块是 IEND，每块的校验和都对，后面没有多余的数据。
"""

from __future__ import annotations

import struct
import zlib

from .limits import ICON_EDGE_MAX

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CHUNK_HEAD = struct.Struct(">I4s")
_CHUNK_CRC = struct.Struct(">I")
_EDGES = struct.Struct(">2I")
_HEADER_LENGTH = 13
_NOT_PNG = "不是完整的 PNG"


def icon_problem(content: bytes) -> str | None:
    chunks = _chunks(content)
    if chunks is None:
        return _NOT_PNG
    kinds = [kind for kind, _ in chunks]
    header = chunks[0][1] if chunks else b""
    if (
        kinds[:1] != [b"IHDR"]
        or kinds[-1:] != [b"IEND"]
        or b"IDAT" not in kinds
        or len(header) != _HEADER_LENGTH
    ):
        return _NOT_PNG
    width, height = _EDGES.unpack_from(header)
    if width != height or not 0 < width <= ICON_EDGE_MAX:
        return f"要是正方形，边长最多 {ICON_EDGE_MAX} 像素"
    return None


def _chunks(content: bytes) -> list[tuple[bytes, bytes]] | None:
    """全部数据块：类型和数据。结构不完整、校验和不对时为空。"""
    if not content.startswith(_SIGNATURE):
        return None
    chunks = []
    position = len(_SIGNATURE)
    while position < len(content):
        body = position + _CHUNK_HEAD.size
        if body > len(content):
            return None
        length, kind = _CHUNK_HEAD.unpack_from(content, position)
        finish = body + length
        position = finish + _CHUNK_CRC.size
        if position > len(content):
            return None
        (crc,) = _CHUNK_CRC.unpack_from(content, finish)
        if zlib.crc32(content[position - _CHUNK_CRC.size - length - len(kind) : finish]) != crc:
            return None
        chunks.append((kind, content[body:finish]))
    return chunks
