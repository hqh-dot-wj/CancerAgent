"""现造的 PNG：灰度，8 位，可以改边长、补到指定的字节数，也可以直接改数据块。"""

from __future__ import annotations

import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"


def chunk(kind: bytes, body: bytes = b"", *, crc: int | None = None) -> bytes:
    actual = zlib.crc32(kind + body)
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc or actual)


def header(width: int, height: int) -> bytes:
    return chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 0, 0, 0, 0))


def pixels(width: int, height: int) -> bytes:
    return chunk(b"IDAT", zlib.compress((b"\x00" + b"\x7f" * width) * height))


def png(width: int, height: int | None = None, *, size: int = 0) -> bytes:
    """size 比图片本身大时，用说明文字的数据块补足。"""
    height = width if height is None else height
    parts = [SIGNATURE, header(width, height), pixels(width, height), chunk(b"IEND")]
    missing = size - sum(len(part) for part in parts)
    if missing > 0:
        parts.insert(2, chunk(b"tEXt", b"Comment\x00" + b"a" * (missing - 12 - 8)))
    return b"".join(parts)
