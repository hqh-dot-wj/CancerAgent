"""一次检查一个进程（docs/design/store-v1.md 4.1、4.6）：真的起 python -m app.checker。

三个外部扫描器这里都跳过，真的在检查器镜像里跑。
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest

from app.checker import launch
from app.checker.contracts import PACKAGE_MAX_BYTES, CheckReport
from app.checker.launch import check_in_process
from app.checker.process import Command, Completed, OutputTooLargeError
from app.checker.report import CheckFailedError, CheckTimeoutError
from app.enums import CheckResult
from tests.support.checks import checker_settings, run_python
from tests.support.packages import function_package

pytestmark = pytest.mark.unit

SETTINGS = checker_settings(checker_skip="guarddog,gitleaks,skill-scanner")


def check(package: bytes) -> CheckReport:
    return asyncio.run(check_in_process(package, SETTINGS))


def test_compliant_package_passes() -> None:
    report = check(function_package())
    assert report.is_complete()
    assert report.passed()


def test_bad_package_is_reported_not_raised() -> None:
    report = check(b"not a zip")
    [result] = report.results
    assert result.result is CheckResult.FAILED
    assert report.inspected is None


def test_oversized_package_has_no_report() -> None:
    with pytest.raises(CheckFailedError):
        check(bytes(PACKAGE_MAX_BYTES + 1))


def test_temporary_directory_is_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    check(function_package())
    assert list(tmp_path.iterdir()) == []


@pytest.mark.security
def test_process_gets_only_the_checker_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """store-checker 不需要任何密钥；环境里有也不往下传，.env 里的设置也被盖掉。"""
    monkeypatch.setenv("STORE_DATABASE_URL", "test-secret-value-01")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:3128")
    seen: list[Command] = []

    async def record(command: Command) -> Completed:
        seen.append(command)
        return Completed(1, b"", "")

    monkeypatch.setattr(launch, "run_command", record)
    with pytest.raises(CheckFailedError):
        check(function_package())
    env = seen[0].env
    assert {name for name in env if name.startswith("STORE_")} == {
        "STORE_APP_ENV",
        "STORE_CHECKER_TOOL_TIMEOUT_SECONDS",
        "STORE_CHECKER_RUN_TIMEOUT_SECONDS",
        "STORE_CHECKER_SKIP",
        "STORE_RUNTIMES_FILE",
        "STORE_LICENSE_ALLOWLIST",
    }
    assert "HTTPS_PROXY" not in env
    assert seen[0].own_group


@pytest.mark.parametrize(
    "done",
    [
        Completed(1, b"", ""),
        Completed(0, b"", ""),
        Completed(0, b"not json", ""),
        Completed(0, b'{"results": [], "inspected": null}', ""),
        Completed(0, b'{"results": []}', ""),
    ],
    ids=["exit-code", "empty", "not-json", "no-results", "wrong-shape"],
)
def test_unusable_outcome_is_raised(done: Completed, monkeypatch: pytest.MonkeyPatch) -> None:
    async def answer(_: Command) -> Completed:
        return done

    monkeypatch.setattr(launch, "run_command", answer)
    with pytest.raises(CheckFailedError):
        check(function_package())


def test_huge_report_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    async def flood(_: Command) -> Completed:
        raise OutputTooLargeError

    monkeypatch.setattr(launch, "run_command", flood)
    with pytest.raises(CheckFailedError, match="检查报告太大"):
        check(function_package())


def test_slow_check_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hang(_: Command) -> Completed:
        await asyncio.sleep(60)
        raise AssertionError("不该等到这里")

    monkeypatch.setattr(launch, "run_command", hang)
    settings = SETTINGS.model_copy(update={"checker_run_timeout_seconds": 1})
    with pytest.raises(CheckTimeoutError, match="检查超过 1 秒没有跑完"):
        asyncio.run(check_in_process(function_package(), settings))


@pytest.mark.security
def test_stuck_checker_thread_does_not_hold_up_the_report(tmp_path: Path) -> None:
    """超时的检查器停不下来，还占着线程；报告照样按时出来，进程也结束。"""
    source = """
import asyncio, functools, time
import app.checker.__main__ as entry
from app.checker.base import Checker

async def stuck(ctx):
    return await asyncio.to_thread(time.sleep, 60)

checks = (Checker("stuck", "1", stuck),)
entry.run_checks = functools.partial(entry.run_checks, checks=checks)
entry.main()
"""
    env = {"STORE_CHECKER_TOOL_TIMEOUT_SECONDS": "3"}
    done = run_python(source, home=tmp_path, env=env, stdin=function_package())
    assert done.exit_code == 0
    report = CheckReport.model_validate_json(done.stdout)
    assert [item.result for item in report.results] == [CheckResult.PASSED, CheckResult.ERROR]


@pytest.mark.security
def test_checker_does_not_load_database_or_storage_code(tmp_path: Path) -> None:
    """store-checker 只用自己的设置：服务和检查进程都不加载数据库、对象存储和仓库的设置。"""
    source = """
import sys
import app.checker.__main__, app.checker.service

unwanted = ("sqlalchemy", "psycopg", "boto3", "tuf", "app.config", "app.database", "app.storage")
print([name for name in unwanted if name in sys.modules])
"""
    done = run_python(source, home=tmp_path)
    assert (done.exit_code, done.stdout.strip()) == (0, b"[]"), done.stderr
