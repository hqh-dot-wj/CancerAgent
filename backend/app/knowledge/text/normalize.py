"""文本规范化：术语、索引、查询共用同一个 fold，三者才能对得上。"""

from __future__ import annotations

import re
import unicodedata

_WHITESPACE = re.compile(r"\s+")


def fold(text: str) -> str:
    """NFKC（全角转半角、兼容字符归一）→ casefold → 连续空白合成一个空格，并去掉首尾空白。"""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _WHITESPACE.sub(" ", folded).strip()


def is_word(token: str) -> bool:
    """至少含一个字母、数字或汉字（str.isalnum 对汉字也为真）。"""
    return any(ch.isalnum() for ch in token)
