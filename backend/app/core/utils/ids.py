"""时间有序 UUIDv7（RFC 9562）与带业务前缀 ID 生成器。

说明：
- UUIDv7 前 48 位为毫秒级 Unix 时间戳，在 PostgreSQL B-Tree 主键索引中顺序追加，
  避免随机 UUIDv4 引发的索引页分裂与写放大；
- 同一毫秒内采用单调递增序号，保证同进程高频生成的严格时间序；
- 支持按 docs/architecture.md 第 10.1 节风格生成可读前缀业务 ID（如 agt_ / kb_ / run_）。
"""

from __future__ import annotations

import secrets
import threading
import time
import uuid

_lock = threading.Lock()
_last_ms = 0
_last_seq = 0
_MAX_RAND_A = 0xFFF  # 12 bit


def uuid7() -> uuid.UUID:
    """生成符合 RFC 9562 Section 5.7 的单调递增 UUIDv7。"""
    global _last_ms, _last_seq

    with _lock:
        now_ms = time.time_ns() // 1_000_000
        if now_ms > _last_ms:
            _last_ms = now_ms
            _last_seq = secrets.randbits(12)
        else:
            _last_seq = (_last_seq + 1) & _MAX_RAND_A
            if _last_seq == 0:
                _last_ms += 1
            now_ms = _last_ms
        rand_a = _last_seq

    rand_b = secrets.randbits(62)
    # 48-bit ts | 4-bit version(0b0111) | 12-bit rand_a | 2-bit variant(0b10) | 62-bit rand_b
    value = (now_ms & 0xFFFFFFFFFFFF) << 80
    value |= 0x7 << 76
    value |= (rand_a & 0xFFF) << 64
    value |= 0x2 << 62
    value |= rand_b & 0x3FFFFFFFFFFFFFFF
    return uuid.UUID(int=value)


def new_prefixed_id(prefix: str) -> str:
    """生成带语义前缀的紧凑时间有序 ID，例如 new_prefixed_id('agt') -> 'agt_019...'。"""
    clean = prefix.strip().rstrip("_")
    if not clean or not clean.replace("-", "").isalnum():
        raise ValueError(f"非法的业务 ID 前缀: {prefix!r}")
    return f"{clean}_{uuid7().hex}"
