"""第三项，代码（docs/design/store-v1.md 4.6）：自己写的 AST 规则，加 Bandit。

只解析，从不导入或执行包里的代码。没声明 subprocess 却起子进程的不通过，其余给警告，由审核员看。
规则见 python_rules.py 和 literals.py。

解析不了、按别的编码解释、或者大得离谱的 Python 文件也不通过：查不了的不能放过去。
"""

from __future__ import annotations

import ast
import asyncio
import codecs
import io
import tokenize
import warnings
from collections.abc import Iterator

from app.checker.bandit_scan import BANDIT_VERSION, scan, without_covered
from app.checker.base import CheckContext, Checker
from app.checker.contracts import Finding
from app.checker.findings import CheckerError, make_finding
from app.checker.literals import literal_hits
from app.checker.python_rules import PROCESS_RULE, Hit, call_hits
from app.enums import FindingLevel

KIB = 1024
SOURCE_MAX_BYTES = 512 * KIB
_ENCODINGS = frozenset({"utf-8", "utf-8-sig", "ascii"})
_UNREADABLE = frozenset({"python-syntax", "source-encoding", "source-too-large"})
_FAILING = _UNREADABLE | {PROCESS_RULE.rule}


def _source_problem(data: bytes) -> Hit | None:
    """rules 按 UTF-8 收下文件，审核员看到的也是 UTF-8；Python 却按文件开头声明的编码执行。"""
    if len(data) > SOURCE_MAX_BYTES:
        return Hit("source-too-large", f"Python 文件超过 {SOURCE_MAX_BYTES // KIB} KiB", 1)
    declared = tokenize.detect_encoding(io.BytesIO(data).readline)[0]
    if codecs.lookup(declared).name not in _ENCODINGS:
        message = f"声明的编码是 {declared}，要是 UTF-8：不然看到的代码和执行的不一样"
        return Hit("source-encoding", message, 1)
    return None


def _file_hits(data: bytes, ctx: CheckContext) -> list[Hit]:
    permissions = ctx.package.facts.permissions
    try:
        problem = _source_problem(data)
        if problem is not None:
            return [problem]
        with warnings.catch_warnings(action="ignore"):
            tree = ast.parse(data)
        return [
            *call_hits(tree, subprocess_declared=bool(permissions["subprocess"])),
            *literal_hits(tree, permissions["network"]),
        ]
    except (SyntaxError, ValueError) as exc:
        line = getattr(exc, "lineno", None) or 1
        return [Hit("python-syntax", "不是合法的 Python 3.13 代码，没法检查", line)]
    except (RecursionError, MemoryError):
        return [Hit("python-syntax", "嵌套太深，没法检查", 1)]


def _finding(file: str, hit: Hit) -> Finding:
    level = FindingLevel.ERROR if hit.rule in _FAILING else FindingLevel.WARNING
    return make_finding(hit.rule, level, hit.message, file=file, line=hit.line)


def _bandit_findings(ctx: CheckContext, own: dict[str, list[Hit]]) -> Iterator[Finding]:
    reported = {(path, hit.rule) for path, hits in own.items() for hit in hits}
    unread = {path for path, rule in reported if rule in _UNREADABLE}
    files = {str(ctx.root.joinpath(*path.split("/"))): path for path in own if path not in unread}
    if not files:
        return
    report = scan(files)
    if report.skipped:
        raise CheckerError(f"Bandit 有 {len(report.skipped)} 个文件没扫成")
    for issue in without_covered(report.issues, reported):
        rule, message = f"bandit.{issue.test_id}", f"Bandit：{issue.text}"
        yield make_finding(rule, FindingLevel.WARNING, message, file=issue.file, line=issue.line)


def inspect(ctx: CheckContext) -> list[Finding]:
    own = {path: _file_hits(data, ctx) for path, data in ctx.python_files()}
    findings = [_finding(path, hit) for path, hits in own.items() for hit in hits]
    return [*findings, *_bandit_findings(ctx, own)]


async def check(ctx: CheckContext) -> list[Finding]:
    return await asyncio.to_thread(inspect, ctx)


CHECKER = Checker(name="code", version=f"1 (bandit {BANDIT_VERSION})", check=check)
