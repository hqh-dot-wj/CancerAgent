"""请求的读取与校验（5.4，store-v1.md 8.2）。

请求是 stdin 上的一行 JSON，以 \\n 结尾，连换行最多 REQUEST_MAX_BYTES 个字节；带包、带工作区的，
后面紧跟 blocks 里写着长度的原始字节。读够了就开始执行，不等 EOF（executor 不半关 stdin）。
executor 已经按 4.3 校验过，这里再按协议查一遍形状，不合格就不执行。
"""

from __future__ import annotations

import keyword
import os
import re
import select
import time

from runner.bundle import package_path_problem
from runner.jsonsafe import SURROGATES, UNSTORABLE, loads_strict, utf8_size, within_depth
from runner.protocol import (
    DEFAULT_ENTRY,
    KIND_ANALYZE,
    KIND_CODE,
    KIND_FUNCTION,
    KIND_SCRIPT,
    OUTPUT_MAX_DEPTH,
    PACKAGE_MAX_BYTES,
    PROTOCOL_VERSION,
    REQUEST_MAX_BYTES,
    SCRIPT_ARG_MAX_BYTES,
    SCRIPT_MAX_ARGS,
    SCRIPT_PATH_MAX_CHARS,
    SNAPSHOT_MAX_BYTES,
    SOURCE_MAX_BYTES,
    BlockSizes,
    RunnerKind,
    RunnerLimits,
    RunnerRequest,
    env_name_allowed,
)

KINDS: dict[str, RunnerKind] = {
    KIND_CODE: KIND_CODE,
    KIND_FUNCTION: KIND_FUNCTION,
    KIND_ANALYZE: KIND_ANALYZE,
    KIND_SCRIPT: KIND_SCRIPT,
}
# 包里的函数写成 模块:函数，和清单里 entry 的写法一样（docs/api/agentpkg/manifest-v1.schema.json）
PACKAGE_ENTRY = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*:[A-Za-z_]\w*", re.ASCII)
PACKAGE_ENTRY_MAX_CHARS = 200
SCRIPT_PREFIX = "scripts/"
SCRIPT_SUFFIX = ".py"
BLOCK_WAIT_SECONDS = 60.0  # 读完那一行以后，再等后面的块最多这么久
READ_CHUNK = 1024 * 1024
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


class RequestReader:
    """依次读 stdin 上的那一行和后面的块。读那一行时多读到的字节留着，算作块的开头。"""

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self._ahead = bytearray()

    def line(self, wait_seconds: float, max_bytes: int = REQUEST_MAX_BYTES) -> bytes | None:
        """读一行请求（连换行最多 max_bytes 个字节），返回不含 \\n 的内容。

        等到超时、或者读到 EOF 时还没有任何数据，返回 None。不会读到第 max_bytes 个字节之后。
        """
        deadline = time.monotonic() + wait_seconds
        buffer = self._ahead
        while (newline := buffer.find(b"\n")) < 0:
            if len(buffer) >= max_bytes:
                raise RequestError(f"请求连换行超过 {max_bytes} 字节")
            chunk = _read_chunk(self._fd, deadline, max_bytes - len(buffer))
            if not chunk:
                if buffer:
                    raise RequestError("请求没有以换行结尾")
                return None
            buffer += chunk
        self._ahead = buffer[newline + 1 :]
        return bytes(buffer[:newline])

    def block(self, size: int, wait_seconds: float = BLOCK_WAIT_SECONDS) -> bytes:
        """读正好 size 个字节；到时间还不够、或者先遇到 EOF，抛 RequestError。"""
        deadline = time.monotonic() + wait_seconds
        data, self._ahead = self._ahead[:size], self._ahead[size:]
        while len(data) < size:
            chunk = _read_chunk(self._fd, deadline, min(READ_CHUNK, size - len(data)))
            if not chunk:
                raise RequestError(f"块不完整：要 {size} 字节，只收到 {len(data)}")
            data += chunk
        return bytes(data)


def read_request_line(
    fd: int, wait_seconds: float, max_bytes: int = REQUEST_MAX_BYTES
) -> bytes | None:
    """只读那一行，见 RequestReader.line。"""
    return RequestReader(fd).line(wait_seconds, max_bytes)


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


def _block_size(value: object, name: str, limit: int) -> int:
    if value is None:
        return 0
    if type(value) is not int or not 0 <= value <= limit:
        raise RequestError(f"blocks.{name} 要是 0–{limit} 之间的整数")
    return value


def _blocks(value: object, kind: RunnerKind) -> BlockSizes:
    """后面两块的长度，缺省时为 0。脚本一定带包；工作区只有脚本能带。"""
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise RequestError("blocks 要是 JSON 对象")
    package = _block_size(value.get("package"), "package", PACKAGE_MAX_BYTES)
    workspace = _block_size(value.get("workspace"), "workspace", SNAPSHOT_MAX_BYTES)
    if package and kind not in (KIND_FUNCTION, KIND_SCRIPT):
        raise RequestError(f"{kind} 不能带包")
    if kind == KIND_SCRIPT and not package:
        raise RequestError("脚本要带包")
    if workspace and kind != KIND_SCRIPT:
        raise RequestError(f"{kind} 不能带工作区")
    return {"package": package, "workspace": workspace}


def _absent(value: object, name: str) -> str:
    """这一种执行用不到的字段：不给，或者给空字符串。"""
    if value not in (None, ""):
        raise RequestError(f"{name} 要为空")
    return ""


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


def _package_entry(value: object) -> str:
    if not isinstance(value, str) or len(value) > PACKAGE_ENTRY_MAX_CHARS:
        raise RequestError("entry 要是 模块:函数")
    if PACKAGE_ENTRY.fullmatch(value) is None:
        raise RequestError("entry 要是 模块:函数")
    return value


def script_problem(path: str) -> str | None:
    """脚本路径不合规的原因：要在 scripts/ 下，以 .py 结尾，是规范的包内路径。"""
    if not path.startswith(SCRIPT_PREFIX) or not path.endswith(SCRIPT_SUFFIX):
        return f"不在 {SCRIPT_PREFIX} 下，或者不是 {SCRIPT_SUFFIX} 文件"
    if path.endswith(f"/{SCRIPT_SUFFIX}"):
        return "没有文件名"
    if len(path) > SCRIPT_PATH_MAX_CHARS:
        return f"超过 {SCRIPT_PATH_MAX_CHARS} 个字符"
    return package_path_problem(path)


def _script(value: object) -> str:
    if not isinstance(value, str):
        raise RequestError("script 要是字符串")
    problem = script_problem(value)
    if problem is not None:
        raise RequestError(f"script {problem}")
    return value


def arg_problem(value: str) -> str | None:
    """一个命令行参数不合规的原因。"""
    if UNSTORABLE.search(value):
        return "有 NUL 或单独的代理字符"
    if utf8_size(value) > SCRIPT_ARG_MAX_BYTES:
        return f"超过 {SCRIPT_ARG_MAX_BYTES} 字节"
    return None


def _args(value: object, kind: RunnerKind) -> list[str]:
    if value is None:
        return []
    if value and kind != KIND_SCRIPT:
        raise RequestError("只有脚本有 args")
    if not isinstance(value, list) or len(value) > SCRIPT_MAX_ARGS:
        raise RequestError(f"args 要是最多 {SCRIPT_MAX_ARGS} 项的数组")
    for item in value:
        problem = arg_problem(item) if isinstance(item, str) else "不是字符串"
        if problem is not None:
            raise RequestError(f"args 里有一项{problem}")
    return list(value)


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


def _program(data: dict[str, object], kind: RunnerKind, blocks: BlockSizes) -> tuple[str, str, str]:
    """（源码，入口，脚本）：三种来源只会有一种，别的要为空。"""
    source, entry, script = data.get("source"), data.get("entry"), data.get("script")
    if kind == KIND_SCRIPT:
        return _absent(source, "source"), _absent(entry, "entry"), _script(script)
    if blocks["package"]:
        return _absent(source, "source"), _package_entry(entry), _absent(script, "script")
    return _source(source), _entry(entry), _absent(script, "script")


def parse_request(line: bytes) -> RunnerRequest:
    """把一行请求解析成 RunnerRequest；不合协议抛 RequestError。

    不认识的字段忽略；redact、egress、script、args、blocks 缺省时补上空值。
    """
    data = _load(line)
    version = data.get("v")
    if type(version) is not int or version != PROTOCOL_VERSION:
        raise RequestError(f"不认识的协议版本：{version!r}")
    kind = _kind(data.get("kind"))
    blocks = _blocks(data.get("blocks"), kind)
    source, entry, script = _program(data, kind, blocks)
    return {
        "v": PROTOCOL_VERSION,
        "kind": kind,
        "source": source,
        "entry": entry,
        "arguments": _object(data, "arguments"),
        "config": _object(data, "config"),
        "idempotency_key": _text(data, "idempotency_key"),
        "env": _env(data.get("env")),
        "limits": _limits(data.get("limits")),
        "redact": _redact(data.get("redact")),
        "egress": _egress(data.get("egress")),
        "script": script,
        "args": _args(data.get("args"), kind),
        "blocks": blocks,
    }
