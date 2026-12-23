"""第六项，说明文本（docs/design/store-v1.md 4.6）。

查这些地方：SKILL.md、技能 references/ 下的文本、README，以及清单里操作和脚本的说明、schema 里的
title 和 description。这些文字会进模型的上下文，或者给审核员和管理员看。

不可见字符不通过，可疑的句式和指引给警告，链接按域名逐个列出。技能的正文太长、说明里用到 bash 或
node 的（装上也跑不了，3.4）也在这里给警告。

还有一条查所有的文本文件，代码也算：一行中间有大段空白，后面的内容被推到屏幕右边之外，审核时容易漏看。
"""

from __future__ import annotations

import asyncio
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from app.checker.base import CheckContext, Checker
from app.checker.contracts import Finding
from app.checker.domains import url_hosts
from app.checker.findings import make_finding
from app.checker.patterns import compile_text
from app.checker.wording import wording_hits
from app.enums import FindingLevel

README = "README.md"
KIB = 1024
BODY_MAX_LINES = 500
BODY_MAX_BYTES = 20 * KIB
GAP_MIN_CHARS = 120
_DESCRIBING = frozenset({"title", "description"})
_UNSUPPORTED = {
    "bash": compile_text(
        r"\bbash\b|\b(?:sh|zsh)\s+\S{1,200}\.sh\b"
        r"|^[ \t]*(?:```|~~~)[ \t]*(?:sh|shell|zsh|console)\b",
        re.IGNORECASE | re.MULTILINE,
    ),
    "node": compile_text(r"\bnode\s+\S{1,200}\.(?:js|mjs|cjs|ts)\b|\bnpx\s+\S"),
}
# 前后都要有内容：行首的缩进、行尾的空白不算。全角空格这类也算空白，不能靠混着写绕过去
_GAP = re.compile(rf"(?<=\S)\s{{{GAP_MIN_CHARS},}}+(?=\S)")
# 对齐过的 Markdown 表格，最后一格右边常有一长串空格，后面只剩框线，不算内容
_LINE_END = " \t\r\n|"


@dataclass(frozen=True, slots=True)
class Source:
    """一段说明。pointer 是它在清单里的位置；文件里的说明没有 pointer，有行号。"""

    file: str
    text: str
    pointer: str = ""

    def finding(self, rule: str, level: FindingLevel, message: str, start: int = 0) -> Finding:
        if self.pointer:
            return make_finding(rule, level, f"{self.pointer}：{message}", file=self.file)
        line = self.text.count("\n", 0, start) + 1
        return make_finding(rule, level, message, file=self.file, line=line)


def _descriptions(manifest: dict[str, Any]) -> Iterator[Source]:
    """清单里每一处 title 和 description，按位置排序。"""
    found: list[tuple[str, str]] = []
    waiting: list[tuple[str, Any]] = [("", manifest)]
    while waiting:
        pointer, node = waiting.pop()
        children = node.items() if isinstance(node, dict) else enumerate(node)
        for key, child in children:
            if isinstance(child, str) and key in _DESCRIBING:
                found.append((f"{pointer}/{key}", child))
            elif isinstance(child, dict | list):
                waiting.append((f"{pointer}/{key}", child))
    for pointer, text in sorted(found):
        yield Source("manifest.json", text, pointer)


def _skill_sources(ctx: CheckContext) -> list[Source]:
    directory = ctx.skill_directory
    if directory is None:
        return []
    references = f"{directory}/references/"
    texts = [file.path for file in ctx.package.files if file.is_text]
    paths = [f"{directory}/SKILL.md", *(path for path in texts if path.startswith(references))]
    return [Source(path, ctx.text(path)) for path in paths]


def _total(count: int) -> str:
    return f"（共 {count} 处）" if count > 1 else ""


def _wording_findings(source: Source) -> Iterator[Finding]:
    for hit in wording_hits(source.text):
        message = f"{hit.wording.message}{_total(hit.count)}：{hit.description}"
        yield source.finding(hit.wording.rule, hit.wording.level, message, hit.start)


def _wide_lines(text: str) -> list[int]:
    """中间有大段空白的行，行号从 1 数。一行一行地看：整篇一起找，表格的框线不好排除。"""
    return [
        number
        for number, line in enumerate(io.StringIO(text), start=1)
        if len(line) > GAP_MIN_CHARS and _GAP.search(line.rstrip(_LINE_END)) is not None
    ]


def _offscreen_findings(ctx: CheckContext) -> Iterator[Finding]:
    message = f"一行中间连着 {GAP_MIN_CHARS} 个以上的空白，后面还有内容，容易漏看"
    for path in (file.path for file in ctx.package.files if file.is_text):
        lines = _wide_lines(ctx.text(path))
        if lines:
            shown = message + _total(len(lines))
            yield make_finding(
                "offscreen-text", FindingLevel.WARNING, shown, file=path, line=lines[0]
            )


def _link_findings(sources: list[Source]) -> Iterator[Finding]:
    seen: set[str] = set()
    for source in sources:
        for host, start in url_hosts(source.text):
            if host not in seen:
                seen.add(host)
                message = f"有指向 {host} 的链接"
                yield source.finding("external-link", FindingLevel.WARNING, message, start)


def _length_findings(ctx: CheckContext) -> Iterator[Finding]:
    skill = ctx.package.skill
    if skill is None:
        return
    lines, size = len(skill.body.splitlines()), len(skill.body.encode())
    if lines > BODY_MAX_LINES or size > BODY_MAX_BYTES:
        message = (
            f"SKILL.md 的正文有 {lines} 行、{size // KIB} KiB，太长了，放进 references/ 更合适"
        )
        file = f"{ctx.skill_directory}/SKILL.md"
        yield make_finding("skill-too-long", FindingLevel.WARNING, message, file=file)


def _runtime_findings(sources: list[Source]) -> Iterator[Finding]:
    """bash 和 node 合成一条，位置是最先用到的那一处。"""
    used = [
        (name, source, match.start())
        for name, pattern in _UNSUPPORTED.items()
        for source in sources
        if (match := pattern.search(source.text)) is not None
    ]
    if used:
        names = "、".join(dict.fromkeys(name for name, _, _ in used))
        message = f"说明里用到了 {names}：技能只能运行清单里列出的 Python 脚本，这些命令跑不了"
        _, source, start = used[0]
        yield source.finding("unsupported-command", FindingLevel.WARNING, message, start)


def inspect(ctx: CheckContext) -> list[Finding]:
    skill = _skill_sources(ctx)
    readme = [Source(README, ctx.text(README))] if README in ctx.files else []
    sources = [*skill, *readme, *_descriptions(ctx.package.facts.manifest)]
    return [
        *(finding for source in sources for finding in _wording_findings(source)),
        *_offscreen_findings(ctx),
        *_link_findings(sources),
        *_length_findings(ctx),
        *_runtime_findings(skill),
    ]


async def check(ctx: CheckContext) -> list[Finding]:
    return await asyncio.to_thread(inspect, ctx)


CHECKER = Checker(name="text", version="1", check=check)
