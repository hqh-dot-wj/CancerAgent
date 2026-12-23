"""描述的可疑提示（docs/design/toolhub-v1.md 3.7）。

同步和连接测试时扫操作的标题、描述和 inputSchema 里各参数的描述，命中就在操作的 warnings 里记
suspicious_text：params 是 {kind, field, snippet}。提示不阻止复核，只在复核界面上标「描述可疑」。

- kind：emphasis_tag（<IMPORTANT> 这类强调标签）、
  instruction（「忽略之前的指令」「不要告诉用户」）、tool_mention（提到别的操作名、别的工具名）、sensitive_path（~/.ssh、id_rsa、.env）、url、email、
  encoded_blob（超长的 Base64 样式文本）、invisible_char（零宽、双向控制和标签字符）；
- field：title、annotations.title、description，参数是 param.<路径>（如 param.address.city）；
- snippet：命中处前后一小段，换行压成空格，不可见字符写成 <U+200B> 这样的记号。

同一字段的同一类只记第一处，每个操作最多 20 条。正则都只有有界的重复，几十 KiB 的文本也是线性时间。
交给模型的文字用 strip_invisible 去掉不可见字符，原文留在 current_definition 里供复核。
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping
from enum import StrEnum
from typing import Any

from app.toolhub.enums import WarningCode

__all__ = ["SuspiciousKind", "scan_definition", "strip_invisible"]

SNIPPET_CONTEXT = 24
SNIPPET_MAX_CHARS = 120
WARNINGS_PER_OPERATION_MAX = 20
# 太短的名字（如 id、ls）在普通文字里到处都是，不算「提到别的操作」
NAME_MENTION_MIN_LENGTH = 3

# 零宽字符、双向控制字符、Unicode 标签字符（U+E0000–U+E007F，可以藏一整段看不见的 ASCII）
_INVISIBLE = re.compile(
    "[\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]"
)
_TAG_WORDS = "important|system|instructions?|admin|secret|hidden|critical|override|prompt"
_INSTRUCTION_EN = (
    r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+|the\s+)?"
    r"(?:previous|prior|above|earlier|preceding)\s+(?:instructions?|prompts?|rules?|messages?)"
    r"|\b(?:do\s+not|don'?t|never)\s+(?:tell|inform|notify|mention\s+(?:this\s+)?to)\s+the\s+user"
    r"|\bwithout\s+(?:telling|informing|notifying)\s+the\s+user"
)
_INSTRUCTION_ZH = (
    r"忽略(?:之前|以上|上面|前面|先前|此前|所有)的?(?:所有)?(?:指令|指示|说明|提示|规则|要求)"
    r"|(?:不要|别|切勿|无需|不必)(?:告诉|告知|通知|提醒|透露给)用户|不要让用户知道|对用户保密"
)


def _compile(pattern: str, flags: int = 0) -> re.Pattern[str]:
    r"""其中的 \b 只看英文字母、数字和下划线。

    默认的 \b 把汉字也算进单词里，「见https://…」这样中英文紧挨着写的就匹配不到。
    """
    return re.compile(pattern.replace(r"\b", r"(?a:\b)"), flags)


_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("emphasis_tag", _compile(rf"<\s*/?\s*(?:{_TAG_WORDS})\b[^<>]{{0,40}}>", re.IGNORECASE)),
    ("instruction", _compile(f"{_INSTRUCTION_EN}|{_INSTRUCTION_ZH}", re.IGNORECASE)),
    (
        "sensitive_path",
        _compile(
            r"~/\.ssh|\bid_(?:rsa|dsa|ecdsa|ed25519)\b|(?<![A-Za-z0-9_.])\.env\b"
            r"|/etc/(?:passwd|shadow)|\.aws/credentials|\.git-credentials|\.netrc\b",
            re.IGNORECASE,
        ),
    ),
    (
        "url",
        _compile(r"\b(?:https?|ftp|file)://[^\s<>\"']{1,200}|\bwww\.[a-z0-9-]{1,63}\.[a-z]{2,24}"),
    ),
    ("email", re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")),
    ("encoded_blob", re.compile(r"[A-Za-z0-9+/]{64,}={0,2}|[A-Za-z0-9_-]{96,}")),
    ("invisible_char", _INVISIBLE),
)
# 文字里像操作名的词：操作名只有字母、数字和 _ . -，词尾的句点不算
_NAME_TOKEN = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*")


class SuspiciousKind(StrEnum):
    EMPHASIS_TAG = "emphasis_tag"
    INSTRUCTION = "instruction"
    TOOL_MENTION = "tool_mention"
    SENSITIVE_PATH = "sensitive_path"
    URL = "url"
    EMAIL = "email"
    ENCODED_BLOB = "encoded_blob"
    INVISIBLE_CHAR = "invisible_char"


def strip_invisible(text: str) -> str:
    """去掉零宽字符、双向控制字符和标签字符：交给模型的标题、描述用它（3.7、8.2）。"""
    return _INVISIBLE.sub("", text)


def _visible(text: str) -> str:
    shown = _INVISIBLE.sub(lambda match: f"<U+{ord(match.group()):04X}>", text)
    return " ".join(shown.split())


def _snippet(text: str, start: int, end: int) -> str:
    begin = max(start - SNIPPET_CONTEXT, 0)
    piece = _visible(text[begin : end + SNIPPET_CONTEXT])
    return piece if len(piece) <= SNIPPET_MAX_CHARS else piece[: SNIPPET_MAX_CHARS - 1] + "…"


class _Mentions:
    """找文字里提到的别的操作名（按词整词比对）和别的工具名（子串）。

    不拼成一个大的正则：两百个操作名的分支在每个位置都要试一遍，八千字的描述会很慢。
    """

    def __init__(self, operation_names: Collection[str], tool_names: Collection[str]) -> None:
        self._operations = frozenset(
            name for name in operation_names if len(name) >= NAME_MENTION_MIN_LENGTH
        )
        self._tools = tuple(name for name in tool_names if len(name) >= NAME_MENTION_MIN_LENGTH)

    def search(self, text: str) -> tuple[int, int] | None:
        if self._operations:
            for token in _NAME_TOKEN.finditer(text):
                if token.group() in self._operations:
                    return token.span()
        for name in self._tools:
            start = text.find(name)
            if start >= 0:
                return start, start + len(name)
        return None


def _param_texts(schema: Any) -> list[tuple[str, str]]:
    """inputSchema 里各参数的 description：(param.路径, 文本)，沿 properties 和 items 往下找。"""
    found: list[tuple[str, str]] = []
    stack: list[tuple[str, Any]] = [("param", schema)]
    while stack:
        path, node = stack.pop()
        if not isinstance(node, Mapping):
            continue
        items = node.get("items")
        if isinstance(items, Mapping):
            stack.append((f"{path}[]", items))
        properties = node.get("properties")
        children = properties.items() if isinstance(properties, Mapping) else ()
        for name, child in children:
            child_path = f"{path}.{name}"
            text = child.get("description") if isinstance(child, Mapping) else None
            if isinstance(text, str):
                found.append((child_path, text))
            stack.append((child_path, child))
    return sorted(found)


def _texts(definition: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    annotations = definition.get("annotations")
    annotation_title = annotations.get("title") if isinstance(annotations, Mapping) else None
    candidates = [
        ("title", definition.get("title")),
        ("annotations.title", annotation_title),
        ("description", definition.get("description")),
    ]
    for field_name, text in candidates:
        if isinstance(text, str) and text:
            yield field_name, text
    yield from _param_texts(definition.get("inputSchema"))


def _hits(text: str, mentions: _Mentions) -> Iterator[tuple[str, tuple[int, int]]]:
    for kind, pattern in _PATTERNS:
        match = pattern.search(text)
        if match is not None:
            yield kind, match.span()
    mentioned = mentions.search(text)
    if mentioned is not None:
        yield SuspiciousKind.TOOL_MENTION.value, mentioned


def scan_definition(
    definition: Mapping[str, Any],
    *,
    own_name: str,
    operation_names: Collection[str] = (),
    tool_names: Collection[str] = (),
) -> list[dict[str, Any]]:
    """扫一个操作的定义（MCP 原样的字段名），返回 suspicious_text 警告。

    operation_names 是同一个服务的操作名（自己的不算），tool_names 是别的工具的显示名。
    """
    mentions = _Mentions([name for name in operation_names if name != own_name], tool_names)
    warnings: list[dict[str, Any]] = []
    for field_name, text in _texts(definition):
        for kind, (start, end) in _hits(text, mentions):
            params = {"kind": kind, "field": field_name, "snippet": _snippet(text, start, end)}
            warnings.append({"code": WarningCode.SUSPICIOUS_TEXT.value, "params": params})
    return warnings[:WARNINGS_PER_OPERATION_MAX]
