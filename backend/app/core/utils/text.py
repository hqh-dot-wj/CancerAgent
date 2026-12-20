"""文本清洗、安全截断与流式 SHA-256 哈希工具。

对齐 docs/architecture.md 第 9.1（文档清洗去重）与第 9.4 节（工具输出截断上限）。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable

_MULTI_BLANK_LINE_RE = re.compile(r"\n{3,}")
_TRAILING_SPACE_RE = re.compile(r"[ \t]+\n")


def normalize_text(text: str) -> str:
    """统一全角半角（NFKC）、换行符规范化、清除行尾空白与连续多空行。"""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _TRAILING_SPACE_RE.sub("\n", normalized)
    normalized = _MULTI_BLANK_LINE_RE.sub("\n\n", normalized)
    return normalized.strip()


def truncate_text(
    text: str,
    *,
    max_chars: int | None = None,
    max_bytes: int | None = None,
    suffix: str = "\n...[truncated]",
) -> str:
    """按字符数或 UTF-8 字节数安全截断文本（不破坏多字节中文 UTF-8 边界）。"""
    result = text
    truncated = False

    if max_chars is not None and len(result) > max_chars:
        keep = max(0, max_chars - len(suffix))
        result = result[:keep]
        truncated = True

    if max_bytes is not None:
        encoded = result.encode("utf-8")
        if len(encoded) > max_bytes:
            suffix_bytes = suffix.encode("utf-8")
            budget = max(0, max_bytes - len(suffix_bytes))
            result = encoded[:budget].decode("utf-8", errors="ignore")
            truncated = True

    return f"{result}{suffix}" if truncated else result


def sha256_hex(data: bytes | str) -> str:
    """计算字节或 UTF-8 字符串的 SHA-256 十六进制摘要。"""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def sha256_stream(chunks: Iterable[bytes]) -> tuple[str, int]:
    """流式计算分片字节的 SHA-256 摘要与总字节数（避免大文件一次性读入内存）。"""
    digest = hashlib.sha256()
    total = 0
    for chunk in chunks:
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total
