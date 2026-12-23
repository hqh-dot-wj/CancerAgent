"""八项检查怎么串起来（docs/design/store-v1.md 4.6）：顺序、各自接住自己的问题、出错不算通过。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.checker import pipeline
from app.checker.base import CheckContext, Checker
from app.checker.checks import CHECKS
from app.checker.contracts import CHECKERS, FINDINGS_MAX, Finding
from app.checker.findings import CheckerError, make_finding
from app.enums import CheckResult, FindingLevel
from app.packages.rules import read_package_files
from tests.support.checks import run_report
from tests.support.packages import function_package, skill_package, zip_bytes

pytestmark = pytest.mark.unit

ALL_TOOLS = "guarddog,gitleaks,skill-scanner"


def checker(name: str, run: Callable[[CheckContext], list[Finding]]) -> Checker:
    async def check(ctx: CheckContext) -> list[Finding]:
        return await asyncio.to_thread(run, ctx)

    return Checker(name=name, version="1", check=check)


def test_checkers_are_the_eight_in_order() -> None:
    assert ("structure", *(item.name for item in CHECKS)) == CHECKERS


@pytest.mark.parametrize("package", [function_package(), skill_package()])
def test_whole_run_reports_every_checker(package: bytes) -> None:
    report = run_report(package, *CHECKS, checker_skip=ALL_TOOLS)
    assert report.is_complete()
    assert report.passed()
    skipped = {"guarddog", "secrets", "skill_scan"}
    assert {item.checker for item in report.results if item.result is not CheckResult.PASSED} == (
        skipped
    )


def test_inspected_comes_from_the_manifest() -> None:
    report = run_report(skill_package())
    assert report.inspected is not None
    assert report.inspected.risk == "L2"
    assert report.inspected.manifest["id"] == "com.example/weekly-report"
    assert report.inspected.permissions["network"] == []
    assert len(report.inspected.permissions_sha256) == 64


@pytest.mark.security
@pytest.mark.parametrize("package", [b"", b"not a zip", zip_bytes({"manifest.json": "{}"})])
def test_nothing_runs_after_a_failed_structure(package: bytes) -> None:
    def fail(_: CheckContext) -> list[Finding]:
        raise AssertionError("不该跑到这里")

    report = run_report(package, checker("after", fail))
    [result] = report.results
    assert (result.checker, result.result) == ("structure", CheckResult.FAILED)
    assert result.findings
    assert report.inspected is None
    assert report.is_complete()
    assert not report.passed()


def test_manifest_problems_point_into_the_manifest() -> None:
    [result] = run_report(zip_bytes({"manifest.json": "{}"})).results
    assert {finding.file for finding in result.findings} == {"manifest.json"}
    assert all("#" not in (finding.file or "") for finding in result.findings)


@pytest.mark.security
def test_crashing_checker_is_an_error_and_the_rest_still_run(tmp_path: Path) -> None:
    """说明里没有异常的内容，也没有路径；细节只在日志里。"""

    def crash(_: CheckContext) -> list[Finding]:
        raise RuntimeError(f"内部细节 {tmp_path}")

    report = run_report(function_package(), checker("crash", crash), checker("fine", lambda _: []))
    _, crashed, fine = report.results
    assert (crashed.result, fine.result) == (CheckResult.ERROR, CheckResult.PASSED)
    assert [finding.message for finding in crashed.findings] == ["检查器内部出错"]
    assert not report.passed()


def test_known_problem_keeps_its_message() -> None:
    def fail(_: CheckContext) -> list[Finding]:
        raise CheckerError("没有找到 demo")

    result = run_report(function_package(), checker("demo", fail)).results[1]
    assert result.result is CheckResult.ERROR
    assert result.findings[0].message == "没有找到 demo"


@pytest.mark.security
def test_checker_that_never_ends_is_an_error() -> None:
    async def hang(_: CheckContext) -> list[Finding]:
        await asyncio.sleep(60)
        return []

    slow = Checker(name="slow", version="1", check=hang)
    report = run_report(function_package(), slow, checker_tool_timeout_seconds=1)
    result = report.results[1]
    assert result.result is CheckResult.ERROR
    assert result.findings[0].message == "超过 1 秒没有跑完"
    assert not report.passed()


@pytest.mark.security
def test_crash_while_reading_the_structure_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(_: bytes) -> Any:
        raise RecursionError("内部细节")

    monkeypatch.setattr(pipeline.structure, "inspect", crash)
    report = run_report(function_package(), checker("after", lambda _: []))
    [result] = report.results
    assert result.result is CheckResult.ERROR
    assert report.is_complete()
    assert not report.passed()


def test_result_follows_the_worst_finding() -> None:
    def finding(level: FindingLevel) -> Finding:
        return make_finding("demo", level, "示例")

    levels = [FindingLevel.INFO, FindingLevel.WARNING, FindingLevel.ERROR]
    checkers = [
        checker(f"up-to-{level}", lambda _, count=index: [finding(item) for item in levels[:count]])
        for index, level in enumerate(levels, start=1)
    ]
    report = run_report(function_package(), *checkers)
    assert [item.result for item in report.results[1:]] == [
        CheckResult.PASSED,
        CheckResult.WARNING,
        CheckResult.FAILED,
    ]


def test_too_many_findings_keep_the_serious_ones() -> None:
    findings = [make_finding("light", FindingLevel.WARNING, "示例")] * (FINDINGS_MAX + 50)
    findings.append(make_finding("heavy", FindingLevel.ERROR, "示例"))
    result = run_report(function_package(), checker("noisy", lambda _: findings)).results[1]
    assert result.result is CheckResult.FAILED
    assert len(result.findings) == FINDINGS_MAX
    assert result.findings[0].rule == "heavy"
    assert result.findings[-1].message == "还有 52 条没有列出"


def test_long_and_unprintable_text_is_cleaned_up() -> None:
    raw = make_finding("r" * 200, FindingLevel.INFO, "a\x00b\nc" + "d" * 2000, file="x\u202e.py")
    assert len(raw.rule) == 100
    assert raw.message.startswith("a<U+0000>b cd")
    assert len(raw.message) == 1000
    assert raw.file == "x<U+202E>.py"


def test_package_is_unpacked_for_the_checkers_and_removed_afterwards() -> None:
    package = skill_package()
    seen: dict[str, Any] = {}

    def look(ctx: CheckContext) -> list[Finding]:
        seen["root"] = ctx.root
        seen["files"] = {
            path.relative_to(ctx.root).as_posix(): path.read_bytes()
            for path in ctx.root.rglob("*")
            if path.is_file()
        }
        return []

    run_report(package, checker("look", look))
    assert seen["files"] == read_package_files(package)
    assert not seen["root"].parent.exists()


@pytest.mark.security
@pytest.mark.parametrize("name", ["../outside.txt", "a/../../outside.txt"])
def test_unpacking_never_writes_outside(name: str, tmp_path: Path) -> None:
    """这种路径 rules 已经拦下了；就算漏过来，这里也不写。"""
    with pytest.raises(ValueError, match="目录外面"):
        pipeline._unpack({name: b"x"}, tmp_path / "package")
    assert not (tmp_path / "outside.txt").exists()
