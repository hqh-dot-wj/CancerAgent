"""平台侧的第二道脱敏（docs/design/executor-v1.md 第 7 节），归 P3。

规则和样例在 docs/api/executor-fixtures/（README.md、redaction.json）。executor 返回前做第一道，
名单是本次的全部密钥值和出网令牌；平台在写执行详情、写日志、交给模型之前，用本次发出去的密钥值
再做一遍，就是这里。两边各写一份，不共享代码，都要和样例完全一致：

- 变体：对密钥本身，以及 splitlines() 切出的每一行，各生成原文、JSON 转义（ensure_ascii 两种）、
  repr 转义、URL 编码（quote、quote_plus）、HTML 转义、hex（大小写）、base64（标准和 URL 安全两种
  字母表，各取整段编码和三种字节对齐下只由密钥决定的那一段）；短于 8 个字符的变体丢掉；
- 替换：全部变体在文本里的每一处出现（可以重叠）按起点排序，重叠或首尾相接的并成一段，每段换成一个
  [已脱敏]，不暴露原值的长度；
- JSON 值：每个字符串都脱敏，对象的键也算；数字、布尔、null 原样不动。两个键脱敏后相同时，后出现的
  覆盖先出现的；
- 这里不截断：executor 已经先脱敏后截断，第二道只替换。

只防无意的泄露：双重 base64、逐字符打印、经网络外传都挡不住（第 13 节列为接受的风险）。
"""

from __future__ import annotations

import base64
import html
import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any
from urllib.parse import quote, quote_plus

__all__ = [
    "MARKER",
    "MIN_VARIANT_LENGTH",
    "Redactor",
    "redact_json",
    "redact_text",
    "secret_variants",
]

MARKER = "[已脱敏]"
MIN_VARIANT_LENGTH = 8
# base64 按 6 位一个字符编码；前面补 0、1、2 个字节，覆盖密钥在一大段数据里的三种起始对齐
_BITS_PER_BYTE = 8
_BITS_PER_CHAR = 6
_ALIGNMENTS = (0, 1, 2)
_PAD_BYTE = b"\0"

type _Encode = Callable[[bytes], bytes]
_BASE64_ALPHABETS: tuple[_Encode, ...] = (base64.b64encode, base64.urlsafe_b64encode)


def _base64_forms(data: bytes, encode: _Encode) -> Iterator[str]:
    """整段编码（带 = 补齐）；再对每种对齐取只由密钥决定的那一段：前面掺了补位字节的字符、
    后面和后续数据拼在同一个字符里的都去掉。"""
    yield encode(data).decode("ascii")
    size = len(data)
    for pad in _ALIGNMENTS:
        text = encode(_PAD_BYTE * pad + data).decode("ascii")
        start = (_BITS_PER_BYTE * pad + _BITS_PER_CHAR - 1) // _BITS_PER_CHAR
        end = _BITS_PER_BYTE * (pad + size) // _BITS_PER_CHAR
        yield text[start:end]


def _forms(value: str) -> Iterator[str]:
    """一个值的全部写法（README 的表），不管长短。"""
    data = value.encode("utf-8")
    yield value
    yield json.dumps(value, ensure_ascii=True)[1:-1]
    yield json.dumps(value, ensure_ascii=False)[1:-1]
    yield repr(value)[1:-1]
    yield quote(value)
    yield quote_plus(value)
    yield html.escape(value)
    yield data.hex()
    yield data.hex().upper()
    for encode in _BASE64_ALPHABETS:
        yield from _base64_forms(data, encode)


def secret_variants(secret: str) -> frozenset[str]:
    """一个密钥要替换的全部写法：密钥本身和它的每一行，短于 8 个字符的已去掉。"""
    found: set[str] = set()
    for value in (secret, *secret.splitlines()):
        found.update(form for form in _forms(value) if len(form) >= MIN_VARIANT_LENGTH)
    return frozenset(found)


def _occurrences(text: str, variants: Sequence[str]) -> list[tuple[int, int]]:
    """每个变体的每一处出现，可以重叠；按起点排序。"""
    spans: list[tuple[int, int]] = []
    for variant in variants:
        start = text.find(variant)
        while start != -1:
            spans.append((start, start + len(variant)))
            start = text.find(variant, start + 1)
    spans.sort()
    return spans


def _merged(spans: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """后一段的起点不大于前一段的终点（重叠或首尾相接）就并成一段。"""
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


class Redactor:
    """一次执行的名单：变体只算一次，输出、错误信息、traceback、stdout、stderr 共用。"""

    def __init__(self, secrets: Iterable[str]) -> None:
        variants: set[str] = set()
        for secret in secrets:
            variants.update(secret_variants(secret))
        self._variants = tuple(sorted(variants))

    @property
    def empty(self) -> bool:
        return not self._variants

    def text(self, text: str) -> str:
        return self._replaced(text, len(text))

    def head(self, text: str) -> str:
        """text 是一段更长的文本的开头：密钥可能正好被切断，认不出来。末尾留出最长的变体那么长，
        不给出去。"""
        longest = max(map(len, self._variants), default=0)
        return self._replaced(text, max(0, len(text) - longest))

    def _replaced(self, text: str, limit: int) -> str:
        """给出 text 的前 limit 个字符，从这一段里开始的密钥整个换掉。"""
        # 变体都不短于 8 个字符：更短的文本里不会有，省掉逐个查找
        if not self._variants or len(text) < MIN_VARIANT_LENGTH:
            return text[:limit]
        pieces: list[str] = []
        cursor = 0
        for start, end in _merged(_occurrences(text, self._variants)):
            if start >= limit:
                break
            pieces.extend((text[cursor:start], MARKER))
            cursor = end
        pieces.append(text[cursor:limit])
        return "".join(pieces)

    def value(self, value: Any) -> Any:
        """JSON 值：字符串和对象的键脱敏，其余原样；嵌套太深时抛 RecursionError，由调用方处理。"""
        if self.empty:
            return value
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, Mapping):
            return {self.text(str(key)): self.value(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [self.value(item) for item in value]
        return value


def redact_text(text: str, secrets: Iterable[str]) -> str:
    return Redactor(secrets).text(text)


def redact_json(value: Any, secrets: Iterable[str]) -> Any:
    return Redactor(secrets).value(value)
