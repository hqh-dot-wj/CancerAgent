"""请求的读取与校验（5.4）。

请求是 stdin 上的一行 JSON，以 \\n 结尾，连换行最多 REQUEST_MAX_BYTES 个字节；读到换行就开始执行，
不等 EOF（executor 不半关 stdin）。executor 已经按 4.3 校验过，这里再按协议查一遍形状，
不合格就不执行。
"""

from __future__ import annotations

import keyword
import os
import select
import time

from runner.jsonsafe import SURROGATES, UNSTORABLE, loads_strict, utf8_size, within_depth
from runner.protocol import (
    DEFAULT_ENTRY,
    KIND_ANALYZE,
    KIND_CODE,
    KIND_FUNCTION,
    OUTPUT_MAX_DEPTH,
    PROTOCOL_VERSION,
    REQUEST_MAX_BYTES,
    SOURCE_MAX_BYTES,
    RunnerKind,
    RunnerLimits,
    RunnerRequest,
    env_name_allowed,
)

KINDS: dict[str, RunnerKind] = {
    KIND_CODE: KIND_CODE,
    KIND_FUNCTION: KIND_FUNCTION,
    KIND_ANALYZE: KIND_ANALYZE,
}
TIMEOUT_MS_MAX = 60 * 60 * 1000  # 运行器认的超时上限，比 executor 的 MAX_TIMEOUT_MS 宽
MEMORY_MB_MIN = 32  # 再小 Python 自己都起不来
MEMORY_MB_MAX = 64 * 1024
BYTES_MAX = 1024 * 1024 * 1024
LIMIT_BOUNDS = {
    "timeout_ms": (1, TIMEOUT_MS_MAX),
    "memory_mb": (MEMORY_MB_MIN, MEMORY_MB_MAX),
    "output_bytes": (1, BYTES_MAX),
    "stream_bytes": (1, BYTES_MAX),
    "stream_total_bytes": (1, BYTES_MAX),
}


class RequestError(Exception):
    """请求不合协议：运行器不写结果帧，以 EXIT_BAD_REQUEST 退出。"""


def _read_chunk(fd: int, deadline: float, size: int) -> bytes:
    """等到 fd 可读再读一块；到截止时间还不可读就返回空。"""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return b""
    ready, _, _ = select.select([fd], [], [], remaining)
    return os.read(fd, size) if ready else b""


def read_request_line(
    fd: int, wait_seconds: float, max_bytes: int = REQUEST_MAX_BYTES
) -> bytes | None:
    """读一行请求（连换行最多 max_bytes 个字节），返回不含 \\n 的内容。

    等到超时、或者读到 EOF 时还没有任何数据，返回 None。不会读到第 max_bytes 个字节之后。
    """
    deadline = time.monotonic() + wait_seconds
    buffer = bytearray()
    while (newline := buffer.find(b"\n")) < 0:
        if len(buffer) >= max_bytes:
            raise RequestError(f"请求连换行超过 {max_bytes} 字节")
        chunk = _read_chunk(fd, deadline, max_bytes - len(buffer))
        if not chunk:
            if buffer:
                raise RequestError("请求没有以换行结尾")
            return None
        buffer += chunk
    return bytes(buffer[:newline])


def _load(line: bytes) -> dict[str, object]:
    try:
        data = loads_strict(line.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise RequestError(f"请求不是合法的 JSON：{exc}") from None
    if not isinstance(data, dict):
        raise RequestError("请求要是 JSON 对象")
    return data


def _kind(value: object) -> RunnerKind:
    kind = KINDS.get(value) if isinstance(value, str) else None
    if kind is None:
        raise RequestError(f"不认识的 kind：{value!r}")
    return kind


def _source(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise RequestError("source 要是非空的字符串")
    if SURROGATES.search(value):
        raise RequestError("source 里有单独的代理字符，不是合法的 UTF-8 文本")
    if utf8_size(value) > SOURCE_MAX_BYTES:
        raise RequestError(f"source 超过 {SOURCE_MAX_BYTES} 字节")
    return value


def _entry(value: object) -> str:
    if value is None or value == "":
        return DEFAULT_ENTRY
    if not isinstance(value, str) or not value.isidentifier() or keyword.iskeyword(value):
        raise RequestError(f"entry 不是合法的函数名：{value!r}")
    return value


def _object(data: dict[str, object], name: str) -> dict[str, object]:
    value = data.get(name)
    if not isinstance(value, dict):
        raise RequestError(f"{name} 要是 JSON 对象")
    if not within_depth(value, OUTPUT_MAX_DEPTH):
        raise RequestError(f"{name} 嵌套超过 {OUTPUT_MAX_DEPTH} 层")
    return value


def _text(data: dict[str, object], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str):
        raise RequestError(f"{name} 要是字符串")
    return value


def _env(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        raise RequestError("env 要是 JSON 对象")
    env: dict[str, str] = {}
    for name, text in value.items():
        if not env_name_allowed(name):
            raise RequestError(f"env 里的名字不合规：{name!r}")
        if not isinstance(text, str) or UNSTORABLE.search(text):
            raise RequestError(f"env 里 {name} 的值要是不含 NUL 的字符串")
        env[name] = text
    return env


def _redact(value: object) -> list[str]:
    """脱敏名单；缺省时为空。每项要是不含 NUL 和单独代理字符的字符串（要能按 UTF-8 编码）。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise RequestError("redact 要是字符串数组")
    for item in value:
        if not isinstance(item, str) or UNSTORABLE.search(item):
            raise RequestError("redact 的每项要是不含 NUL 的字符串")
    return list(value)


def _egress(value: object) -> bool:
    """要不要起转发；缺省时为 false。"""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise RequestError("egress 要是布尔值")
    return value


def _bounded_int(value: object, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise RequestError(f"limits.{name} 要是 {low}–{high} 之间的整数")
    return value


def _limits(value: object) -> RunnerLimits:
    if not isinstance(value, dict):
        raise RequestError("limits 要是 JSON 对象")
    checked = {
        name: _bounded_int(value.get(name), name, low, high)
        for name, (low, high) in LIMIT_BOUNDS.items()
    }
    return {
        "timeout_ms": checked["timeout_ms"],
        "memory_mb": checked["memory_mb"],
        "output_bytes": checked["output_bytes"],
        "stream_bytes": checked["stream_bytes"],
        "stream_total_bytes": checked["stream_total_bytes"],
    }


def parse_request(line: bytes) -> RunnerRequest:
    """把一行请求解析成 RunnerRequest；不合协议抛 RequestError。

    不认识的字段忽略；redact、egress 缺省时补上空列表和 false。
    """
    data = _load(line)
    version = data.get("v")
    if type(version) is not int or version != PROTOCOL_VERSION:
        raise RequestError(f"不认识的协议版本：{version!r}")
    return {
        "v": PROTOCOL_VERSION,
        "kind": _kind(data.get("kind")),
        "source": _source(data.get("source")),
        "entry": _entry(data.get("entry")),
        "arguments": _object(data, "arguments"),
        "config": _object(data, "config"),
        "idempotency_key": _text(data, "idempotency_key"),
        "env": _env(data.get("env")),
        "limits": _limits(data.get("limits")),
        "redact": _redact(data.get("redact")),
        "egress": _egress(data.get("egress")),
    }
