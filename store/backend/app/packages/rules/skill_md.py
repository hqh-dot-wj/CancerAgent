"""SKILL.md（docs/design/store-v1.md 3.4）：Agent Skills 的 frontmatter 和正文。

frontmatter 先按 YAML 的事件走一遍，再用 safe_load 读值。锚点、别名、重复的键、<< 和类型标签都不收：
不同的 YAML 库对它们的处理不一样，审核时看到的和运行时读到的就可能不是一回事。原文里也不能有不可见
字符：YAML 把 U+0085、U+2028 这些当换行，看原文的人看不出后面多了一个键。
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import yaml

from .content import TEXT_MESSAGE
from .issues import Issue, IssueCode, IssueLog
from .limits import FRONTMATTER_MAX_BYTES, SKILL_MD_MAX_BYTES, shown_size
from .model import SkillDocument
from .text import LINE_CHARS, decode_text, hidden_problem

NAME_MAX = 64
DESCRIPTION_MAX = 1024
COMPATIBILITY_MAX = 500
METADATA_MAX = 20
# 规范里的六个键，前两个必填。值是最多几个字符；没有另外规定的，受 frontmatter 的大小限制
_TEXTS = {
    "name": NAME_MAX,
    "description": DESCRIPTION_MAX,
    "license": FRONTMATTER_MAX_BYTES,
    "compatibility": COMPATIBILITY_MAX,
    "allowed-tools": FRONTMATTER_MAX_BYTES,
}
_REQUIRED = ("name", "description")
_METADATA = "metadata"
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_DOCUMENT = re.compile(
    r"---[ \t]*\r?\n(?P<header>.*?)^---[ \t]*\r?(?:\n|\Z)(?P<body>.*)", re.DOTALL | re.MULTILINE
)
_DEPTH_MAX = 2  # 最外层和 metadata
_MERGE = "<<"


class _Refused(Exception):
    """读不出 frontmatter，不用再查里面的键。"""

    def __init__(self, message: str, code: IssueCode = IssueCode.SKILL_INVALID) -> None:
        super().__init__(message)
        self.code = code


def inspect_skill_md(
    content: bytes, *, directory: str, path: str
) -> tuple[SkillDocument | None, tuple[Issue, ...]]:
    """directory 是技能目录名，要和 name 相同；path 是报问题用的包内路径。有问题时第一项为空。"""
    log = IssueLog()
    try:
        header, body = _split(content)
        values = _frontmatter(header)
    except _Refused as exc:
        log.add(exc.code, path, str(exc))
        return None, log.items()
    for problem in _problems(values, directory):
        log.add(IssueCode.SKILL_INVALID, path, problem)
    return None if log else _document(values, body), log.items()


def _split(content: bytes) -> tuple[str, str]:
    if len(content) > SKILL_MD_MAX_BYTES:
        raise _Refused(f"最多 {shown_size(SKILL_MD_MAX_BYTES)}", IssueCode.PACKAGE_TOO_LARGE)
    text = decode_text(content)
    if text is None:
        raise _Refused(TEXT_MESSAGE, IssueCode.PACKAGE_TEXT_NOT_UTF8)
    found = _DOCUMENT.match(text)
    if found is None:
        raise _Refused("开头要有 frontmatter，前后各一行 ---")
    if len(found["header"].encode("utf-8")) > FRONTMATTER_MAX_BYTES:
        raise _Refused(f"frontmatter 最多 {shown_size(FRONTMATTER_MAX_BYTES)}")
    return found["header"], found["body"]


# ---------------------------------------------------------------- 读 frontmatter


def _frontmatter(header: str) -> dict[Any, Any]:
    problem = hidden_problem(header.replace("\r\n", "\n"), allowed=LINE_CHARS)
    if problem is not None:
        raise _Refused(f"frontmatter {problem}")
    try:
        _check_events(yaml.parse(header, Loader=yaml.SafeLoader))
        values = yaml.safe_load(header)
    except (yaml.YAMLError, ValueError, OverflowError) as exc:
        # 后两种来自取值写坏的日期和数字，如 2024-13-45
        raise _Refused("frontmatter 不是合法的 YAML") from exc
    if not isinstance(values, dict):
        raise _Refused("frontmatter 要是键值对")
    return values


@dataclass(slots=True)
class _Level:
    """正在读的一层。映射里键和值交替出现，列表里只有值。"""

    is_mapping: bool
    keys: set[str] = field(default_factory=set)
    at_key: bool = True


def _check_events(events: Iterator[Any]) -> None:
    levels: list[_Level] = []
    for event in events:
        if isinstance(event, yaml.CollectionEndEvent):
            levels.pop()
        elif isinstance(event, yaml.NodeEvent):
            _check_node(event)
            if levels and levels[-1].is_mapping:
                _check_position(event, levels[-1])
            if isinstance(event, yaml.CollectionStartEvent):
                levels.append(_Level(isinstance(event, yaml.MappingStartEvent)))
        if len(levels) > _DEPTH_MAX:
            raise _Refused("frontmatter 嵌套太深")


def _check_node(event: Any) -> None:
    if isinstance(event, yaml.AliasEvent) or event.anchor is not None:
        raise _Refused("frontmatter 不能用锚点和别名")
    if event.tag is not None:
        raise _Refused("frontmatter 不能写类型标签")


def _check_position(event: Any, level: _Level) -> None:
    """映射里的一个节点：是键的话，要是没出现过的标量。"""
    if level.at_key:
        if not isinstance(event, yaml.ScalarEvent) or event.value == _MERGE:
            raise _Refused("frontmatter 的键要是普通的字符串")
        if event.value in level.keys:
            raise _Refused(f"frontmatter 有重复的键 {event.value}")
        level.keys.add(event.value)
    level.at_key = not level.at_key


# ---------------------------------------------------------------- 六个键


def _problems(values: dict[Any, Any], directory: str) -> Iterator[str]:
    for key in values:
        if key not in _TEXTS and key != _METADATA:
            yield f"frontmatter 不能有 {key}"
    for key in _REQUIRED:
        if key not in values:
            yield f"frontmatter 缺少 {key}"
    for key, limit in _TEXTS.items():
        problem = _text_problem(values[key], limit) if key in values else None
        if problem is not None:
            yield f"{key} {problem}"
    name = values.get("name", directory)
    if name != directory:
        yield f"name 要和目录名 {directory} 相同"
    elif _NAME.fullmatch(name) is None:
        yield "name 只能用小写字母、数字和连字符，连字符不能在首尾，也不能连着写"
    if _METADATA in values:
        yield from _metadata_problems(values[_METADATA])


def _text_problem(value: object, limit: int) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return "要是字符串，不能为空"
    if len(value) > limit:
        return f"最多 {limit} 个字符"
    return hidden_problem(value, allowed=LINE_CHARS)


def _metadata_problems(value: object) -> Iterator[str]:
    if not isinstance(value, dict):
        yield "metadata 要是键值对"
        return
    if len(value) > METADATA_MAX:
        yield f"metadata 最多 {METADATA_MAX} 项"
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            yield f"metadata 的键和值都要是字符串：{key}"
        elif hidden_problem(f"{key}{item}", allowed=LINE_CHARS) is not None:
            yield f"metadata 不能有不可见字符或控制字符：{key}"


def _document(values: dict[Any, Any], body: str) -> SkillDocument:
    return SkillDocument(
        name=values["name"],
        description=values["description"],
        body=body,
        license=values.get("license"),
        compatibility=values.get("compatibility"),
        metadata=values.get(_METADATA, {}),
        allowed_tools=values.get("allowed-tools"),
    )
