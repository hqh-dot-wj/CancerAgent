"""检查任务给审核策略取的事实（docs/design/store-v1.md 4.5 第 3 步）。

发布者、以前的审核、上一个已发布版本。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from app.checker.job import handle_check_version
from app.enums import ActiveStatus, CheckResult, ReviewDecision, VersionStatus
from app.ids import utcnow
from app.jobs.context import JobContext, JobRun
from app.packages.rules import inspect_package
from app.packages.tables import PackageVersionTable
from app.review.tables import ReviewTable
from tests.support.accounts import add_publisher
from tests.support.checks import complete_report
from tests.support.fakes import FakeCheckRunner
from tests.support.packages import function_manifest, function_package
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration

VERSION = "1.5.0"


def permissions_of(**manifest: Any) -> dict[str, Any]:
    package = function_package(function_manifest(**manifest))
    return inspect_package(package).facts.permissions


def _review(version_id: str, decision: ReviewDecision) -> ReviewTable:
    return ReviewTable(
        version_id=version_id, reviewer_id="acc_test", decision=decision.value, comment="示例意见"
    )


async def check(
    ctx: JobContext,
    *,
    others: tuple[tuple[str, VersionStatus, dict[str, Any]], ...] = (),
    uploads: tuple[tuple[str, ReviewDecision | None], ...] = (),
    reviewed: ReviewDecision | None = None,
    new_publisher: bool = False,
    publisher_status: ActiveStatus = ActiveStatus.ACTIVE,
    results: dict[str, CheckResult] | None = None,
    settings: dict[str, Any] | None = None,
    **manifest: Any,
) -> PackageVersionTable:
    """检查一个 1.5.0，返回检查完的版本。

    others 是包里已有的版本：(版本号, 状态, 权限摘要)。uploads 是没通过的上传：
    (版本号, 审核结论)，结论为空的是自动检查没通过。reviewed 是这个版本自己以前的审核结论。
    """
    package = function_package(function_manifest(version=VERSION, **manifest))
    async with ctx.session_factory() as session, session.begin():
        publisher = await add_publisher(session)
        publisher.first_approved_at = None if new_publisher else utcnow()
        publisher.status = publisher_status.value
        parent = await add_package(session, publisher)
        for number, decision in uploads:
            upload = await add_version(session, parent, number, VersionStatus.REJECTED)
            if decision is not None:
                session.add(_review(upload.id, decision))
        for number, status, permissions in others:
            await add_version(session, parent, number, status, permissions=permissions)
        row = await add_version(
            session,
            parent,
            VERSION,
            VersionStatus.CHECKING,
            artifact=(ctx.storage, package),
        )
        if reviewed is not None:
            session.add(_review(row.id, reviewed))
    active = replace(
        ctx,
        checker=FakeCheckRunner(complete_report(package, **(results or {}))),
        settings=ctx.settings.model_copy(update={"review_policy": "risk"} | (settings or {})),
    )
    await handle_check_version(active, JobRun({"version_id": row.id}, 1, False))
    async with ctx.session_factory() as session:
        return await session.get_one(PackageVersionTable, row.id)


async def test_first_version_of_a_new_publisher(job_context: JobContext) -> None:
    version = await check(job_context, new_publisher=True)
    assert (version.status, version.review_reasons) == ("in_review", ["new_publisher"])


async def test_disabled_publisher_is_always_reviewed(job_context: JobContext) -> None:
    """停用的时候已经上传的还会接着检查，通过了也不直接签名。"""
    version = await check(job_context, publisher_status=ActiveStatus.DISABLED)
    assert (version.status, version.review_reasons) == ("in_review", ["publisher_disabled"])


@pytest.mark.security
@pytest.mark.parametrize(
    ("history", "asked"),
    [
        ({"reviewed": ReviewDecision.REJECT}, True),
        ({"uploads": ((VERSION, ReviewDecision.REJECT),)}, True),
        ({"uploads": ((VERSION, None),)}, False),
        ({"uploads": (("1.4.0", ReviewDecision.REJECT),)}, False),
        ({"reviewed": ReviewDecision.APPROVE}, False),
    ],
    ids=["rechecked", "uploaded-again", "failed-checks-only", "another-number", "approved"],
)
async def test_reviewers_rejection_is_not_overturned_by_the_checks(
    history: dict[str, Any], asked: bool, job_context: JobContext
) -> None:
    """人驳回过的版本号，重新检查、重新上传以后自动检查通过了，也还要人看过。"""
    version = await check(job_context, **history)
    assert version.review_reasons == (["previously_rejected"] if asked else [])
    assert version.status == ("in_review" if asked else "signing")


async def test_high_risk_and_wildcard_come_from_the_manifest(job_context: JobContext) -> None:
    operation = function_manifest()["operations"][0] | {"sideEffect": True}
    version = await check(
        job_context, operations=[operation], permissions={"network": ["*.example.test"]}
    )
    assert (version.status, version.risk) == ("in_review", "L2")
    assert version.review_reasons == ["high_risk", "wildcard_domain"]


async def test_checker_warning(job_context: JobContext) -> None:
    version = await check(job_context, results={"license": CheckResult.WARNING})
    assert version.review_reasons == ["check_warning"]


NARROW = {"permissions": {"network": ["api.example.test"]}}
WIDE = {"permissions": {"network": ["api.example.test", "cdn.example.test"]}}
LONGER = {"permissions": {"limits": {"timeoutSeconds": 60}}}


@pytest.mark.parametrize(
    ("others", "expanded"),
    [
        ((), False),
        ((("1.0.0", VersionStatus.PUBLISHED, {}),), True),
        ((("1.0.0", VersionStatus.WITHDRAWN, {}),), True),
        ((("1.0.0", VersionStatus.PUBLISHED, LONGER),), False),
        # 和版本号比它低的里面最高的比
        (
            (
                ("1.0.0", VersionStatus.PUBLISHED, {}),
                ("1.4.0", VersionStatus.PUBLISHED, LONGER),
                ("2.0.0", VersionStatus.PUBLISHED, {}),
            ),
            False,
        ),
        # 吊销的、没上过架的不算
        (
            (
                ("1.0.0", VersionStatus.PUBLISHED, {}),
                ("1.3.0", VersionStatus.REVOKED, LONGER),
                ("1.4.0", VersionStatus.IN_REVIEW, LONGER),
            ),
            True,
        ),
        ((("2.0.0", VersionStatus.PUBLISHED, {}),), False),
    ],
    ids=["none", "published", "withdrawn", "same", "highest-below", "never-listed", "only-higher"],
)
async def test_permissions_are_compared_with_the_previous_published_version(
    others: tuple[tuple[str, VersionStatus, dict[str, Any]], ...],
    expanded: bool,
    job_context: JobContext,
) -> None:
    """这一版把时限加到 60 秒。"""
    rows = tuple((number, status, permissions_of(**kept)) for number, status, kept in others)
    version = await check(job_context, others=rows, **LONGER)
    assert version.review_reasons == (["permissions_expanded"] if expanded else [])
    assert version.status == ("in_review" if expanded else "signing")


async def test_new_domain_expands_permissions(job_context: JobContext) -> None:
    rows = (("1.0.0", VersionStatus.PUBLISHED, permissions_of(**NARROW)),)
    version = await check(job_context, others=rows, **WIDE)
    assert "permissions_expanded" in version.review_reasons


@pytest.mark.parametrize(("percent", "reasons"), [(0, []), (100, ["sampled"])])
async def test_sampling_percentage_comes_from_the_settings(
    percent: int, reasons: list[str], job_context: JobContext
) -> None:
    version = await check(job_context, settings={"review_l1_sample_percent": percent}, **NARROW)
    assert (version.risk, version.review_reasons) == ("L1", reasons)
