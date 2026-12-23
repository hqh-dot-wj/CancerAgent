"""命名空间的格式，以及证明域名所有权的 TXT 记录（docs/design/store-v1.md 3.2、4.3）。"""

from __future__ import annotations

import re

from app.columns import NAMESPACE_MAX_LENGTH

RECORD_LABEL = "_agentpkg-challenge"
VALUE_PREFIX = "agentpkg-verification="
_SEGMENT = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# 反向域名，2–8 段
_NAMESPACE = re.compile(rf"{_SEGMENT}(?:\.{_SEGMENT}){{1,7}}")


def is_namespace(value: str) -> bool:
    return len(value) <= NAMESPACE_MAX_LENGTH and _NAMESPACE.fullmatch(value) is not None


def record_name(namespace: str) -> str:
    """com.example → _agentpkg-challenge.example.com。"""
    return ".".join([RECORD_LABEL, *reversed(namespace.split("."))])


def record_value(token: str) -> str:
    return f"{VALUE_PREFIX}{token}"
