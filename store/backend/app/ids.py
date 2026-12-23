"""带前缀的时间有序 ID（UUIDv7）和 UTC 时间。"""

from __future__ import annotations

import secrets
import time
import uuid
from datetime import UTC, datetime

ID_MAX_LENGTH = 64
_TIMESTAMP_SHIFT = 80
_VERSION_SHIFT = 76
_RAND_A_SHIFT = 64
_VARIANT_SHIFT = 62
_VERSION = 7
_VARIANT = 2
_RAND_A_BITS = 12
_NS_PER_MS = 1_000_000


def _uuid7() -> uuid.UUID:
    """RFC 9562 的 UUIDv7：前 48 位是毫秒时间戳，主键按时间追加。"""
    value = (time.time_ns() // _NS_PER_MS) << _TIMESTAMP_SHIFT
    value |= _VERSION << _VERSION_SHIFT
    value |= secrets.randbits(_RAND_A_BITS) << _RAND_A_SHIFT
    value |= _VARIANT << _VARIANT_SHIFT
    value |= secrets.randbits(_VARIANT_SHIFT)
    return uuid.UUID(int=value)


def new_id(prefix: str) -> str:
    """如 new_id("pkg") → pkg_0190…。"""
    return f"{prefix}_{_uuid7().hex}"


def utcnow() -> datetime:
    return datetime.now(tz=UTC)
