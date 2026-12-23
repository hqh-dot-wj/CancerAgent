"""把检查器查到的东西整理成报告里的问题（docs/design/store-v1.md 4.6）。

说明里会引用包里的内容，那是不受信的：控制字符和不可见字符写成 <U+200B> 这样的记号，过长的截断。
这样看报告的人看得见，数据库也存得下（JSONB 不收 NUL 和落单的代理字符）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.checker.contracts import FINDINGS_MAX, Finding
from app.enums import CheckResult, FindingLevel

RULE_MAX_CHARS = 100
MESSAGE_MAX_CHARS = 1000
FILE_MAX_CHARS = 1000
_LEVELS = (FindingLevel.ERROR, FindingLevel.WARNING, FindingLevel.INFO)


class CheckerError(Exception):
    """检查器自己出了问题，不是包的问题。说明会写进报告，不带内部路径。"""


@dataclass(frozen=True, slots=True)
class Outcome:
    result: CheckResult
    findings: list[Finding]


def visible(text: str) -> str:
    """看不见的字符写成 <U+200B>，其余原样。"""
    return "".join(char if char.isprintable() else f"<U+{ord(char):04X}>" for char in text)


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def make_finding(
    rule: str,
    level: FindingLevel,
    message: str,
    *,
    file: str | None = None,
    line: int | None = None,
) -> Finding:
    return Finding(
        rule=clip(visible(rule), RULE_MAX_CHARS),
        level=level,
        file=clip(visible(file), FILE_MAX_CHARS) if file else None,
        line=line,
        message=clip(visible(" ".join(message.split())), MESSAGE_MAX_CHARS),
    )


def conclude(findings: Sequence[Finding]) -> Outcome:
    """有 error 级的不通过，有 warning 级的给警告。重的排在前面，太多时从轻的开始省略。"""
    levels = {item.level for item in findings}
    result = CheckResult.PASSED
    if FindingLevel.ERROR in levels:
        result = CheckResult.FAILED
    elif FindingLevel.WARNING in levels:
        result = CheckResult.WARNING
    ordered = sorted(findings, key=lambda item: _LEVELS.index(item.level))
    if len(ordered) > FINDINGS_MAX:
        kept = ordered[: FINDINGS_MAX - 1]
        note = f"还有 {len(ordered) - len(kept)} 条没有列出"
        ordered = [*kept, make_finding("truncated", FindingLevel.INFO, note)]
    return Outcome(result, ordered)


def broken(rule: str, message: str) -> Outcome:
    """检查器出错、超时或没跑。"""
    return Outcome(CheckResult.ERROR, [make_finding(rule, FindingLevel.ERROR, message)])
