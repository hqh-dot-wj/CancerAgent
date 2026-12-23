"""跑单个检查器、现造报告，以及假的外部扫描器。

外部扫描器要起子进程，Windows 上测试用的 Selector 事件循环起不了，所以这里用 asyncio.run 另起一个
默认的循环；调用它的测试写成普通函数。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.checker.base import Checker
from app.checker.contracts import CHECKERS, CheckerResult, CheckReport, InspectedOut
from app.checker.findings import make_finding
from app.checker.pipeline import run_checks
from app.checker.process import Command, Completed, clean_env, run_command
from app.checker.settings import CheckerSettings
from app.enums import CheckResult, FindingLevel
from app.packages.rules import inspect_package
from tests.support.fakes import checker_result

BACKEND_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_LIMIT = 1024 * 1024
RUN_SECONDS = 30
_FINDING_LEVELS = {
    CheckResult.FAILED: FindingLevel.ERROR,
    CheckResult.ERROR: FindingLevel.ERROR,
    CheckResult.WARNING: FindingLevel.WARNING,
}


def checker_settings(**overrides: object) -> CheckerSettings:
    return CheckerSettings(_env_file=None, **overrides)


def run_report(package: bytes, *checkers: Checker, **settings: object) -> CheckReport:
    return asyncio.run(run_checks(package, checker_settings(**settings), checkers))


def run_one(checker: Checker, package: bytes, **settings: object) -> CheckerResult:
    """包的结构要合规，返回这一个检查器的结论。"""
    structure, *rest = run_report(package, checker, **settings).results
    assert structure.result is CheckResult.PASSED, structure.findings
    return rest[0]


def rules_of(result: CheckerResult) -> set[str]:
    return {finding.rule for finding in result.findings}


def python_command(
    source: str,
    *arguments: str,
    home: Path,
    env: Mapping[str, str] | None = None,
    **options: Any,
) -> Command:
    """另起一个 Python 跑 source，环境和检查进程一样。"""
    return Command(
        argv=(sys.executable, "-c", source, *arguments),
        cwd=BACKEND_ROOT,
        env=clean_env(home) | dict(env or {}),
        **({"output_limit": OUTPUT_LIMIT} | options),
    )


def run_python(source: str, *arguments: str, **options: Any) -> Completed:
    async def run() -> Completed:
        async with asyncio.timeout(RUN_SECONDS):
            return await run_command(python_command(source, *arguments, **options))

    return asyncio.run(run())


def install_tool(directory: Path, name: str, source: str) -> None:
    """在 directory 里放一个叫 name 的可执行文件，内容是一段 Python。"""
    script = directory / f"fake_{name}.py"
    script.write_text(source, encoding="utf-8")
    if sys.platform == "win32":
        launcher = directory / f"{name}.cmd"
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        launcher = directory / name
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        launcher.chmod(0o755)


def complete_report(package: bytes, **results: CheckResult) -> CheckReport:
    """八项齐全的报告。results 按检查器的名字改结论，不通过、警告和出错的各带一条说明。"""
    facts = inspect_package(package).facts
    inspected = InspectedOut(
        manifest=facts.manifest,
        risk=facts.risk,
        permissions=facts.permissions,
        permissions_sha256=facts.permissions_sha256,
    )
    items = []
    for name in CHECKERS:
        result = results.get(name, CheckResult.PASSED)
        item = checker_result(name, result)
        level = _FINDING_LEVELS.get(result)
        if level is not None:
            item.findings.append(make_finding(f"{name}-demo", level, "示例"))
        items.append(item)
    return CheckReport(results=items, inspected=inspected)
