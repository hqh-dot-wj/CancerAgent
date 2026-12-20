"""名称的规范化与校验：用户显示名、部门名、角色名、角色描述共用一份规则，违反时 422。

- NFC 规范化后去首尾空白：同一个字的不同编码（如字母加组合重音）统一成一种，入库的、唯一约束
  比较的都是规范化后的值。不用 NFKC：它会把全角标点折成半角（「（）：」→「():」），中文名称会变样；
- 拒绝控制字符（Cc）、格式字符（Cf，含零宽字符、双向控制符）、行与段分隔符（Zl、Zp）、
  私用区字符（Co）、代理码位（Cs）：它们看不见或会改变显示顺序，能让两个不同的名字看起来一样；
- 部门名另外不能含斜杠及形似斜杠的字符：前端用「 / 」拼部门路径，名字里带斜杠就能冒充另一条路径；
- 角色描述在多行文本框里填写，允许换行（\\r\\n、\\r 统一成 \\n），其余规则相同。

用法：Annotated[str, Field(min_length=1, max_length=N), NAME_RULE]。规则放在最后、最先执行：
先规范化再做长度约束，长度按规范化之后的字数算。
"""

from __future__ import annotations

import unicodedata

from pydantic import BeforeValidator

FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Co", "Cs"})
LINE_BREAK = "\n"
# 斜杠与形似斜杠的字符：全角斜杠、分数斜线、除号斜线、大斜线、制表符斜线
PATH_SEPARATORS = frozenset("/\uff0f\u2044\u2215\u29f8\u2571")
# 报错里最多列出几个违规字符
SHOWN_CHARS_MAX = 5


def normalize_name(value: str, *, multiline: bool = False) -> str:
    """NFC、去首尾空白，再逐字检查类别；有违规字符时 ValueError，列出前几个的码位。"""
    text = unicodedata.normalize("NFC", value)
    if multiline:
        text = text.replace("\r\n", LINE_BREAK).replace("\r", LINE_BREAK)
    text = text.strip()
    bad = [ch for ch in dict.fromkeys(text) if _forbidden(ch, multiline=multiline)]
    if bad:
        shown = "、".join(f"U+{ord(ch):04X}" for ch in bad[:SHOWN_CHARS_MAX])
        raise ValueError(f"不能包含不可见字符或控制字符（{shown}）")
    return text


def normalize_group_name(value: str) -> str:
    name = normalize_name(value)
    if PATH_SEPARATORS.intersection(name):
        raise ValueError("部门名不能包含斜杠「/」或形似斜杠的字符")
    return name


def _forbidden(ch: str, *, multiline: bool) -> bool:
    if multiline and ch == LINE_BREAK:
        return False
    return unicodedata.category(ch) in FORBIDDEN_CATEGORIES


def _single_line(value: object) -> object:
    """不是字符串时原样交给后面的类型校验报错。"""
    return normalize_name(value) if isinstance(value, str) else value


def _multiline(value: object) -> object:
    return normalize_name(value, multiline=True) if isinstance(value, str) else value


def _group_name(value: object) -> object:
    return normalize_group_name(value) if isinstance(value, str) else value


NAME_RULE = BeforeValidator(_single_line)
TEXT_RULE = BeforeValidator(_multiline)
GROUP_NAME_RULE = BeforeValidator(_group_name)
