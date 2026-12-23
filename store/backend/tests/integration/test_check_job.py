"""检查任务（docs/design/store-v1.md 4.5、4.6）：写报告、定状态；重试、吊销、重复执行都不乱。"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

import pytest
from sqlalchemy import select, update

from app.checker.contracts import CheckReport
from app.checker.job import ArtifactError, CheckIncompleteError, handle_check_version
from app.enums import CheckResult, VersionStatus
from app.ids import utcnow
from app.jobs.context import JobContext, JobRun
from app.jobs.tables import JobTable
from app.packages.tables import CheckReportTable, PackageTable, PackageVersionTable
from tests.support.accounts import add_publisher
from tests.support.audits import audit_rows
from tests.support.checks import complete_report, run_report
from tests.support.fakes import FakeCheckRunner
from tests.support.packages import FUNCTION_ID, function_manifest, function_package
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration

PACKAGE = function_package(function_manifest(displayName="新名字", summary="新简介"))
TARGET = f"{FUNCTION_ID}@1.0.0"
LAST = 3


@dataclass
class Bench:
    """一个刚上传、等着检查的版本。发布者以前过过审，所以 risk 策略下不用审。"""

    ctx: JobContext
    runner: FakeCheckRunner
    version_id: str

    async def run(self, attempt: int = 1) -> None:
        run = JobRun({"version_id": self.version_id}, attempt, attempt == LAST)
        await handle_check_version(self.ctx, run)

    async def version(self) -> PackageVersionTable:
        async with self.ctx.session_factory() as session:
            return await session.get_one(PackageVersionTable, self.version_id)

    async def package(self) -> PackageTable:
        async with self.ctx.session_factory() as session:
            return await session.get_one(PackageTable, FUNCTION_ID)

    async def reports(self) -> list[CheckReportTable]:
        table = CheckReportTable
        async with self.ctx.session_factory() as session:
            stmt = select(table).where(table.version_id == self.version_id)
            return list(await session.scalars(stmt.order_by(table.position)))

    async def jobs(self) -> list[str]:
        async with self.ctx.session_factory() as session:
            return list(await session.scalars(select(JobTable.kind)))

    async def set_status(self, status: VersionStatus) -> None:
        table = PackageVersionTable
        async with self.ctx.session_factory() as session, session.begin():
            stmt = update(table).where(table.id == self.version_id).values(status=status.value)
            await session.execute(stmt)


async def make_bench(ctx: JobContext, package: bytes = PACKAGE, **settings: Any) -> Bench:
    runner = FakeCheckRunner(complete_report(PACKAGE))
    async with ctx.session_factory() as session, session.begin():
        publisher = await add_publisher(session)
        publisher.first_approved_at = utcnow()
        row = await add_version(
            session,
            await add_package(session, publisher),
            status=VersionStatus.CHECKING,
            artifact=(ctx.storage, package),
        )
    active = replace(ctx, checker=runner, settings=ctx.settings.model_copy(update=settings))
    return Bench(active, runner, row.id)


@pytest.fixture
async def bench(job_context: JobContext) -> Bench:
    return await make_bench(job_context)


async def assert_untouched(bench: Bench) -> None:
    """还在检查中，什么都没写。"""
    version = await bench.version()
    assert (version.status, version.manifest, version.risk) == ("checking", None, None)
    assert await bench.reports() == []
    assert await bench.jobs() == []
    assert await audit_rows(bench.ctx.session_factory) == []


# ---- 通过


async def test_passing_version_waits_for_review_by_default(bench: Bench) -> None:
    await bench.run()
    assert bench.runner.packages == [PACKAGE]
    version, report = await bench.version(), bench.runner.report
    assert report is not None and report.inspected is not None
    assert (version.status, version.review_reasons) == ("in_review", ["policy"])
    assert version.manifest == report.inspected.manifest
    assert (version.risk, version.permissions) == ("L0", report.inspected.permissions)
    assert version.permissions_sha256 == report.inspected.permissions_sha256
    assert await bench.jobs() == []


async def test_report_is_stored_in_order(bench: Bench) -> None:
    report = complete_report(PACKAGE, text=CheckResult.WARNING)
    bench.runner.report = report
    await bench.run()
    rows = await bench.reports()
    assert [row.position for row in rows] == list(range(8))
    for row, item in zip(rows, report.results, strict=True):
        assert (row.checker, row.checker_version) == (item.checker, item.checker_version)
        assert (row.result, row.started_at) == (item.result, item.started_at)
        assert row.findings == [finding.model_dump(mode="json") for finding in item.findings]


async def test_risk_policy_publishes_a_plain_version(job_context: JobContext) -> None:
    bench = await make_bench(job_context, review_policy="risk")
    await bench.run()
    version = await bench.version()
    assert (version.status, version.review_reasons) == ("signing", [])
    assert await bench.jobs() == ["publish_changes"]


async def test_package_takes_the_name_of_the_latest_upload(bench: Bench) -> None:
    await bench.run()
    package = await bench.package()
    assert (package.display_name, package.summary) == ("新名字", "新简介")


async def test_older_version_does_not_rename_the_package(bench: Bench) -> None:
    """重新检查旧版本时，包的名字还是最近一次上传的。"""
    async with bench.ctx.session_factory() as session, session.begin():
        package = await session.get_one(PackageTable, FUNCTION_ID)
        await add_version(session, package, "2.0.0", VersionStatus.CHECKING)
    await bench.run()
    assert (await bench.version()).status == "in_review"
    assert (await bench.package()).display_name == "回声"


# ---- 不通过


@pytest.mark.security
async def test_failed_check_rejects_the_version(job_context: JobContext) -> None:
    """不用审核的策略下也不会签名；结构通过了，所以清单照样写入，发布者看得到权限和文件。"""
    bench = await make_bench(job_context, review_policy="risk")
    bench.runner.report = complete_report(PACKAGE, secrets=CheckResult.FAILED)
    await bench.run()
    version = await bench.version()
    assert (version.status, version.review_reasons) == ("rejected", [])
    assert version.manifest is not None
    assert await bench.jobs() == []
    assert (await bench.reports())[4].result == "failed"


async def test_failed_structure_leaves_the_manifest_empty(job_context: JobContext) -> None:
    bench = await make_bench(job_context, package=b"not a zip")
    bench.runner.report = await asyncio.to_thread(run_report, b"not a zip")
    await bench.run()
    version = await bench.version()
    assert (version.status, version.manifest, version.risk) == ("rejected", None, None)
    assert version.permissions_sha256 is None
    assert [row.checker for row in await bench.reports()] == ["structure"]
    assert (await bench.package()).display_name == "回声"


@pytest.mark.security
@pytest.mark.parametrize(
    "change",
    [{"id": "com.example/other-tool"}, {"version": "1.0.1"}],
    ids=["id", "version"],
)
async def test_manifest_of_another_version_is_rejected(
    change: dict[str, str], bench: Bench
) -> None:
    """上传时记下的和检查时读到的不同：理论上不会，真出现了不能当作这个版本通过。"""
    bench.runner.report = complete_report(function_package(function_manifest(**change)))
    await bench.run()
    version = await bench.version()
    assert (version.status, version.manifest) == ("rejected", None)
    [row] = await bench.reports()
    assert (row.checker, row.result) == ("structure", "failed")
    assert row.findings[0]["rule"] == "PACKAGE_IDENTITY_MISMATCH"


# ---- 出错和重试


async def _use_error_result(bench: Bench) -> None:
    bench.runner.report = complete_report(PACKAGE, guarddog=CheckResult.ERROR)


async def _use_unreachable_checker(bench: Bench) -> None:
    bench.runner.error = RuntimeError("连不上 http://checker.internal:8003")


async def _use_missing_artifact(bench: Bench) -> None:
    bench.ctx.storage.objects.clear()


async def _use_changed_artifact(bench: Bench) -> None:
    objects = bench.ctx.storage.objects
    objects.update({key: data[:-1] + b"\x01" for key, data in objects.items()})


type Break = Callable[[Bench], Awaitable[None]]


@pytest.mark.security
@pytest.mark.parametrize(
    ("break_it", "error"),
    [
        (_use_error_result, CheckIncompleteError),
        (_use_unreachable_checker, RuntimeError),
        (_use_missing_artifact, ArtifactError),
        (_use_changed_artifact, ArtifactError),
    ],
    ids=["checker-error", "unreachable", "artifact-missing", "artifact-changed"],
)
async def test_errors_are_retried_and_rejected_in_the_end(
    break_it: Break, error: type[Exception], bench: Bench
) -> None:
    """前两次抛异常、什么都不写；最后一次记成不通过，报告里有 error。从来不会变成通过。"""
    await break_it(bench)
    for attempt in range(1, LAST):
        with pytest.raises(error):
            await bench.run(attempt)
        await assert_untouched(bench)
    await bench.run(LAST)
    assert (await bench.version()).status == "rejected"
    rows = await bench.reports()
    assert "error" in {row.result for row in rows}
    messages = " ".join(finding["message"] for row in rows for finding in row.findings)
    assert "checker.internal" not in messages
    assert await bench.jobs() == []


async def test_retry_that_succeeds_is_a_normal_pass(bench: Bench) -> None:
    bench.runner.error = RuntimeError("连不上")
    with pytest.raises(RuntimeError):
        await bench.run()
    bench.runner.error = None
    await bench.run(2)
    assert (await bench.version()).status == "in_review"


async def test_failure_is_final_even_when_another_checker_broke(bench: Bench) -> None:
    """已经有一项不通过，重试也不会变成通过，直接驳回。"""
    bench.runner.report = complete_report(
        PACKAGE, code=CheckResult.FAILED, guarddog=CheckResult.ERROR
    )
    await bench.run()
    assert (await bench.version()).status == "rejected"


async def test_report_that_cannot_be_stored_ends_in_rejection(bench: Bench) -> None:
    """写库也可能失败：重试，最后一次给一个结局，不会永远停在检查中。"""
    report = complete_report(PACKAGE)
    assert report.inspected is not None
    report.inspected.risk = "L9"
    bench.runner.report = report
    with pytest.raises(Exception, match="ck_package_version_risk"):
        await bench.run()
    await assert_untouched(bench)
    await bench.run(LAST)
    assert (await bench.version()).status == "rejected"
    [row] = await bench.reports()
    assert row.findings[0]["message"] == "检查没有跑完，仓库人员可以重新检查"


# ---- 吊销、重复执行


@pytest.mark.security
async def test_version_that_is_no_longer_checking_is_left_alone(bench: Bench) -> None:
    """吊销整个包时，还在排队的版本已经驳回了。"""
    await bench.set_status(VersionStatus.REJECTED)
    await bench.run()
    assert bench.runner.packages == []
    assert (await bench.version()).status == "rejected"
    assert await bench.reports() == []


@pytest.mark.security
async def test_revocation_during_the_check_wins(job_context: JobContext) -> None:
    """检查跑着的时候包被吊销：检查通过也不改状态、不签名。"""
    bench = await make_bench(job_context, review_policy="risk")

    class Revoking(FakeCheckRunner):
        async def run(self, package: bytes) -> CheckReport:
            await bench.set_status(VersionStatus.REJECTED)
            return await super().run(package)

    bench.ctx = replace(bench.ctx, checker=Revoking(complete_report(PACKAGE)))
    await bench.run()
    version = await bench.version()
    assert (version.status, version.manifest) == ("rejected", None)
    assert await bench.reports() == []
    assert await bench.jobs() == []


async def test_unknown_version_is_a_no_op(bench: Bench) -> None:
    await handle_check_version(bench.ctx, JobRun({"version_id": "ver_missing"}, 1, False))
    await assert_untouched(bench)


async def test_running_twice_changes_nothing(bench: Bench) -> None:
    await bench.run()
    first = [(row.id, row.checker) for row in await bench.reports()]
    await bench.run(2)
    assert [(row.id, row.checker) for row in await bench.reports()] == first
    assert len(await audit_rows(bench.ctx.session_factory, "version.check")) == 1


async def test_two_runs_at_once_write_one_result(job_context: JobContext) -> None:
    """租约过期以后两个 worker 可能在跑同一个任务。"""
    bench = await make_bench(job_context, review_policy="risk")
    await asyncio.gather(bench.run(), bench.run(2))
    assert (await bench.version()).status == "signing"
    assert len(await bench.reports()) == 8
    assert await bench.jobs() == ["publish_changes"]
    assert len(await audit_rows(bench.ctx.session_factory, "version.check")) == 1


async def test_recheck_replaces_the_whole_report(bench: Bench) -> None:
    bench.runner.report = complete_report(PACKAGE, code=CheckResult.FAILED)
    await bench.run()
    await bench.set_status(VersionStatus.CHECKING)
    bench.runner.report = complete_report(PACKAGE, text=CheckResult.WARNING)
    await bench.run()
    results = {row.checker: row.result for row in await bench.reports()}
    assert len(results) == 8
    assert (results["code"], results["text"]) == ("passed", "warning")
    version = await bench.version()
    assert (version.status, version.review_reasons) == ("in_review", ["policy", "check_warning"])


# ---- 审计


@pytest.mark.parametrize(
    ("results", "summary"),
    [
        ({}, {"status": "in_review", "review_reasons": ["policy"]}),
        (
            {"text": CheckResult.WARNING},
            {
                "status": "in_review",
                "review_reasons": ["policy", "check_warning"],
                "warning": ["text"],
            },
        ),
        (
            {"code": CheckResult.FAILED, "secrets": CheckResult.FAILED},
            {"status": "rejected", "failed": ["code", "secrets"]},
        ),
    ],
    ids=["passed", "warning", "failed"],
)
async def test_every_outcome_is_audited(
    results: dict[str, CheckResult], summary: dict[str, object], bench: Bench
) -> None:
    bench.runner.report = complete_report(PACKAGE, **results)
    await bench.run()
    [event] = await audit_rows(bench.ctx.session_factory)
    assert (event.action, event.actor_id, event.outcome) == ("version.check", "system", "success")
    assert (event.target_type, event.target_id) == ("version", TARGET)
    assert {key: event.summary[key] for key in summary} == summary
    assert hashlib.sha256(PACKAGE).hexdigest() not in str(event.summary)
