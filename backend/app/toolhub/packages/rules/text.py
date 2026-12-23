"""文字的公共规则：不可见字符、显示名、UTF-8。

不可见字符的类别和平台的 app/iam/schemas/names.py 一致：控制字符（Cc）、格式字符（Cf，含零宽字符、
双向控制符）、行与段分隔符（Zl、Zp）、私用区（Co）、代理码位（Cs）。另外加上填充符：类别上是字母或者
组合记号，显示出来却是空的，名字里只写它就像没有名字。
"""

from __future__ import annotations

import unicodedata

HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Co", "Cs"})
FILLERS = frozenset("\u034f\u115f\u1160\u3164\uffa0")  # 组合用连接符，韩文的填充符
NUL = "\x00"
LINE_CHARS = "\n\t"  # 可以分行的文字里，控制字符只放过这两个
# 说明里最多列出几个违规字符
_SHOWN_CHARS_MAX = 5


def is_hidden(char: str) -> bool:
    return char in FILLERS or unicodedata.category(char) in HIDDEN_CATEGORIES


def hidden_problem(text: str, *, allowed: str = "") -> str | None:
    bad = [char for char in dict.fromkeys(text) if char not in allowed and is_hidden(char)]
    if not bad:
        return None
    shown = "、".join(f"U+{ord(char):04X}" for char in bad[:_SHOWN_CHARS_MAX])
    return f"不能有不可见字符或控制字符（{shown}）"


def name_problem(text: str) -> str | None:
    """显示名、摘要的规则。平台存名字前会先规范化；包的内容不能改，所以要求写的就是规范化后的样子。"""
    if not unicodedata.is_normalized("NFC", text):
        return "要用 NFC 形式的字符"
    if text != text.strip():
        return "首尾不能有空白"
    return hidden_problem(text)


def shortened(text: str, max_length: int) -> str:
    return text if len(text) <= max_length else f"{text[: max_length - 1]}…"


def escaped(text: str) -> str:
    """不可见字符写成转义，这样报问题时看得见。"""
    return "".join(f"\\u{ord(char):04x}" if is_hidden(char) else char for char in text)


def decode_text(content: bytes) -> str | None:
    """文本文件的内容。不是 UTF-8，或者有 NUL 字符（数据库存不了，也说明不是文本）时为空。"""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if NUL in text else text
