"""第一道脱敏（docs/design/executor-v1.md 第 7 节），规则和样例在 docs/api/executor-fixtures/。

名单是这次执行的全部密钥值和出网令牌。对每个值本身，以及 str.splitlines() 切出的每一行，
生成这些写法：
- 原文；JSON 转义（ensure_ascii 两种）；repr 转义；URL 编码（quote、quote_plus）；HTML 转义；
- hex，大小写各一份；
- base64 和 URL 安全的 base64：整段编码，以及值前面掺了 0、1、2 个字节时完全由值决定的那一段。
短于 MIN_VARIANT_LENGTH 个字符的写法丢掉。替换时找出每个写法的每一处出现（可以重叠），按起点排序，
相交或首尾相接的区间合并成一段，每段换成一个 MARKER，不暴露原值的长度。

先脱敏，后截断：截断的位置按原文算，命中先在整段里找，跨过截断处的整段换成标记（redact_prefix）。
只用标准库：运行器在沙箱里截断之前用它，executor 返回前也用它（app/redact.py）。
值要能按 UTF-8 编码：executor 的密钥来自 protobuf 的 string，运行器读请求时也查过。
只防无意的泄露：双重 base64、逐字符打印这类有意的外传挡不住。
"""

from __future__ import annotations

import base64
import html
import json
import urllib.parse
from collections.abc import Callable, Iterable, Iterator

from runner.jsonsafe import ELLIPSIS

MARKER = "[已脱敏]"
MIN_VARIANT_LENGTH = 8
# 多个字符串合在一起找时的分隔：JSON 里的字符串和写法都不含 NUL，命中不会跨过它
SEPARATOR = "\x00"
BASE64_GROUP_BYTES = 3  # 值在一大段 base64 里可能从一组 3 个字节里的第 0、1、2 个字节开始
BITS_PER_BYTE = 8
BITS_PER_CHAR = 6
FIRST_CHAR_ROUNDING = BITS_PER_CHAR - 1  # 向上取整：跳过和前面的补位字节拼在一起的字符

Span = tuple[int, int]
Encoder = Callable[[bytes], bytes]


def _base64_forms(data: bytes, encode: Encoder) -> set[str]:
    """整段编码，加上三种对齐下只含值本身的那一段（前后和别的字节拼在一个字符里的去掉）。"""
    forms = {encode(data).decode("ascii")}
    size = len(data)
    for padding in range(BASE64_GROUP_BYTES):
        encoded = encode(b"\0" * padding + data).decode("ascii")
        start = (BITS_PER_BYTE * padding + FIRST_CHAR_ROUNDING) // BITS_PER_CHAR
        stop = BITS_PER_BYTE * (padding + size) // BITS_PER_CHAR
        forms.add(encoded[start:stop])
    return forms


def _forms(value: str) -> set[str]:
    data = value.encode("utf-8")
    hexed = data.hex()
    forms = {
        value,
        json.dumps(value, ensure_ascii=True)[1:-1],
        json.dumps(value, ensure_ascii=False)[1:-1],
        repr(value)[1:-1],
        urllib.parse.quote(value),
        urllib.parse.quote_plus(value),
        html.escape(value),
        hexed,
        hexed.upper(),
    }
    forms |= _base64_forms(data, base64.b64encode)
    return forms | _base64_forms(data, base64.urlsafe_b64encode)


def variants(secret: str) -> list[str]:
    """一个值的全部写法：去重，按码点升序，短于 MIN_VARIANT_LENGTH 个字符的丢掉。"""
    forms: set[str] = set()
    for piece in {secret, *secret.splitlines()}:
        forms |= _forms(piece)
    return sorted(form for form in forms if len(form) >= MIN_VARIANT_LENGTH)


def _occurrences(text: str, variant: str) -> Iterator[Span]:
    """variant 在 text 里的每一处出现，可以重叠。"""
    size = len(variant)
    start = text.find(variant)
    while start >= 0:
        yield start, start + size
        start = text.find(variant, start + 1)


def _merge(hits: list[Span]) -> list[Span]:
    """按起点排好的区间：后一段的起点不大于前一段的终点（相交或首尾相接）就并成一段。"""
    merged: list[Span] = []
    for start, stop in hits:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
        else:
            merged.append((start, stop))
    return merged


def _map_strings(value: object, convert: Callable[[str], str]) -> object:
    """把 JSON 值里的每个字符串（含对象的键）换成 convert 的结果；先换键再换值，顺序固定。"""
    if isinstance(value, str):
        return convert(value)
    if isinstance(value, list):
        return [_map_strings(item, convert) for item in value]
    if isinstance(value, dict):
        return {
            convert(key) if isinstance(key, str) else key: _map_strings(item, convert)
            for key, item in value.items()
        }
    return value


class Redactor:
    """一次执行的脱敏名单。没有任何写法时，各个方法原样返回。"""

    __slots__ = ("_joinable", "_variants", "max_bytes", "max_chars")

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        found: set[str] = set()
        for secret in secrets:
            found.update(variants(secret))
        self._variants = tuple(sorted(found))
        self._joinable = not any(SEPARATOR in variant for variant in found)
        self.max_chars = max((len(variant) for variant in found), default=0)
        self.max_bytes = max((len(variant.encode("utf-8")) for variant in found), default=0)

    @property
    def active(self) -> bool:
        return bool(self._variants)

    def spans(self, text: str) -> list[Span]:
        """命中的区间，已经合并、按起点排好。"""
        hits = sorted(hit for variant in self._variants for hit in _occurrences(text, variant))
        return _merge(hits)

    def redact_prefix(self, text: str, end: int) -> str:
        """text[:end] 脱敏后的结果。命中在整段 text 里找，跨过 end 的整段换成标记，后面的不要。"""
        if not self._variants:
            return text[:end]
        pieces: list[str] = []
        position = 0
        for start, stop in self.spans(text):
            if start >= end:
                break
            pieces += (text[position:start], MARKER)
            position = stop
        pieces.append(text[position:end])
        return "".join(pieces)

    def redact(self, text: str) -> str:
        return self.redact_prefix(text, len(text))

    def clip(self, text: str, limit: int) -> str:
        """先脱敏，后截断到最多 limit 个字符，截掉的部分用省略号代替（同 jsonsafe.clip_chars）。

        命中至少 MIN_VARIANT_LENGTH 个字符，标记只有 5 个，所以没截断时脱敏不会变长。
        """
        if len(text) <= limit:
            return self.redact(text)
        end = limit - len(ELLIPSIS)
        window = text[: limit + self.max_chars]  # 跨过截断处的命中，在这个窗口里一定是完整的
        return self.redact_prefix(window, end)[:end] + ELLIPSIS

    def redact_strings(self, texts: list[str]) -> list[str]:
        """逐个脱敏，结果和逐个调 redact 相同；能合起来时用 NUL 连成一段一起找，省掉逐个扫描。"""
        if not self._variants:
            return list(texts)
        if not self._joinable or any(SEPARATOR in text for text in texts):
            return [self.redact(text) for text in texts]
        return self.redact(SEPARATOR.join(texts)).split(SEPARATOR)

    def redact_json(self, value: object) -> object:
        """JSON 值里的每个字符串（含键）脱敏，数、布尔、null 不动。

        两个键脱敏后相同时，后出现的覆盖先出现的。
        """
        if not self._variants:
            return value
        found: list[str] = []

        def collect(text: str) -> str:
            found.append(text)
            return text

        _map_strings(value, collect)
        replacements = iter(self.redact_strings(found))
        return _map_strings(value, lambda _: next(replacements))


NO_REDACTION = Redactor()
