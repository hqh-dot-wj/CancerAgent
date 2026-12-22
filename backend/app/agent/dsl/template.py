"""模板切分（docs/design/agent-v1.md 第 2.6 节）：切成文字段和占位段，抽出引用，不渲染。

渲染在 runtime 的 engine/render.py。引用校验、渲染和前端的模板编辑器用同一个正则，
哪些算占位符、哪些原样保留，见 docs/api/dsl-fixtures/templates.json。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = [
    "PLACEHOLDER_RE",
    "RefSegment",
    "TemplateSegment",
    "TextSegment",
    "parse_template",
    "template_refs",
]

# 第 2.6 节的正则。不匹配的花括号原样保留，也没有转义语法
PLACEHOLDER_RE = re.compile(r"\{\{#([a-z][a-z0-9_]{0,31})\.([a-z][a-z0-9_]{0,63})#\}\}")


@dataclass(frozen=True, slots=True)
class TextSegment:
    """原样输出的文字。"""

    text: str


@dataclass(frozen=True, slots=True)
class RefSegment:
    """一个占位符。namespace 是 sys、conv、start 或节点 id。"""

    namespace: str
    name: str
    raw: str  # 原文，如 {{#agent.text#}}


# 写成普通赋值而不是 type 语句：调用方要拿它做 isinstance
TemplateSegment = TextSegment | RefSegment


def parse_template(text: str) -> tuple[TemplateSegment, ...]:
    """按出现顺序切分。文字段只出现在两个占位符之间，相邻的自然合成一段；空串返回 ()。"""
    segments: list[TemplateSegment] = []
    cursor = 0
    for match in PLACEHOLDER_RE.finditer(text):
        if match.start() > cursor:
            segments.append(TextSegment(text[cursor : match.start()]))
        segments.append(RefSegment(match.group(1), match.group(2), match.group(0)))
        cursor = match.end()
    if cursor < len(text):
        segments.append(TextSegment(text[cursor:]))
    return tuple(segments)


def template_refs(text: str) -> tuple[tuple[str, str], ...]:
    """模板引用的变量 (namespace, name)，按首次出现去重。"""
    refs: dict[tuple[str, str], None] = {}
    for match in PLACEHOLDER_RE.finditer(text):
        refs.setdefault((match.group(1), match.group(2)), None)
    return tuple(refs)
