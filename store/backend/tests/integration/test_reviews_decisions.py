"""通过、驳回、重新检查（docs/design/store-v1.md 4.5、4.7）。"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.checker.job import handle_check_version
from app.enums import CheckResult, ReviewReason, VersionStatus
from app.ids import utcnow
from app.jobs.context import JobContext, JobRun
from app.jobs.queue import PRIORITY_NORMAL
from app.packages.tables import CheckReportTable
from app.publishers.tables import PublisherTable
from app.review.schemas import ChecklistItem
from app.review.tables import ReviewTable
from tests.conftest import StoreApi
from tests.support.checks import complete_report
from tests.support.fakes import FakeCheckRunner
from tests.support.packages import FUNCTION_ID, function_package
from tests.support.stage import Caller, Stage, set_stage
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration
FULL_CHECKLIST = [item.value for item in ChecklistItem]
APPROVE = {"checklist": FULL_CHECKLIST}
REJECT = {"comment": "  域名没有声明  "}


@pytest.fixture
async def stage(api: StoreApi) -> Stage:
    return await set_stage(api)


def _claimed_by(caller: Caller, minutes: int = 5) -> dict[str, Any]:
    return {
        "claimed_by": caller.account.id,
        "claimed_until": utcnow() + timedelta(minutes=minutes),
    }


async def _seed(
    stage: Stage, status: VersionStatus = VersionStatus.IN_REVIEW, **columns: Any
) -> str:
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        version = await add_version(
            session,
            package,
            status=status,
            review_reasons=[ReviewReason.POLICY.value],
            **columns,
        )
    return version.id


async def _reviews(stage: Stage) -> list[ReviewTable]:
    async with stage.api.db() as session:
        return list(await session.scalars(select(ReviewTable).order_by(ReviewTable.id)))


async def _first_approved_at(stage: Stage) -> datetime | None:
    async with stage.api.db() as session:
        publisher = await session.get_one(PublisherTable, stage.publisher.id)
        return publisher.first_approved_at


async def test_approval_sends_the_version_to_signing(stage: Stage) -> None:
    version_id = await _seed(stage, **_claimed_by(stage.reviewer))
    # 顺序、重复都不影响
    body = {"checklist": FULL_CHECKLIST[::-1], "comment": "可以"}
    response = await stage.reviewer.http.post(f"/reviews/{version_id}/approve", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "signing"
    row = await stage.version(version_id)
    assert (row.status, row.claimed_by, row.claimed_until) == ("signing", None, None)
    (review,) = await _reviews(stage)
    assert (review.version_id, review.reviewer_id) == (version_id, stage.reviewer.account.id)
    assert (review.decision, review.comment) == ("approve", "可以")
    assert review.checklist == FULL_CHECKLIST
    assert await stage.jobs() == [("publish_changes", {}, PRIORITY_NORMAL)]
    assert await _first_approved_at(stage) is not None
    (event,) = await stage.events("version.approve")
    assert (event.outcome, event.target_id) == ("success", f"{FUNCTION_ID}@1.0.0")


async def test_first_approval_time_is_never_rewritten(stage: Stage) -> None:
    earlier = datetime(2026, 1, 1, tzinfo=UTC)
    async with stage.api.db() as session, session.begin():
        publisher = await session.get_one(PublisherTable, stage.publisher.id)
        publisher.first_approved_at = earlier
    version_id = await _seed(stage, **_claimed_by(stage.reviewer))
    await stage.reviewer.http.post(f"/reviews/{version_id}/approve", json=APPROVE)
    assert await _first_approved_at(stage) == earlier


@pytest.mark.parametrize("skipped", [*FULL_CHECKLIST, None])
async def test_every_checklist_item_must_be_ticked(stage: Stage, skipped: str | None) -> None:
    """少一项，或者一项都没勾，都通过不了。"""
    version_id = await _seed(stage, **_claimed_by(stage.reviewer))
    ticked = [item for item in FULL_CHECKLIST if item != skipped] if skipped else []
    response = await stage.reviewer.http.post(
        f"/reviews/{version_id}/approve", json={"checklist": ticked}
    )
    assert (response.status_code, response.json()["code"]) == (400, "CHECKLIST_INCOMPLETE")
    row = await stage.version(version_id)
    assert (row.status, row.claimed_by) == ("in_review", stage.reviewer.account.id)
    assert (await _reviews(stage), await stage.jobs()) == ([], [])
    assert await _first_approved_at(stage) is None


async def test_rejection_keeps_the_comment_for_the_publisher(stage: Stage) -> None:
    version_id = await _seed(stage, **_claimed_by(stage.reviewer))
    response = await stage.reviewer.http.post(f"/reviews/{version_id}/reject", json=REJECT)
    assert (response.status_code, response.json()["status"]) == (200, "rejected")
    detail = (await stage.owner.http.get(f"/packages/{FUNCTION_ID}/versions/1.0.0")).json()
    assert (detail["status"], detail["claim"]) == ("rejected", None)
    assert [review["comment"] for review in detail["reviews"]] == ["域名没有声明"]
    assert await stage.jobs() == []
    assert await _first_approved_at(stage) is None
    (event,) = await stage.events("version.reject")
    assert (event.outcome, event.target_id) == ("success", f"{FUNCTION_ID}@1.0.0")


@pytest.mark.parametrize("comment", [None, "", "   ", "长" * 2001, "空\x00字符"])
async def test_rejection_needs_a_comment(stage: Stage, comment: str | None) -> None:
    version_id = await _seed(stage, **_claimed_by(stage.reviewer))
    response = await stage.reviewer.http.post(
        f"/reviews/{version_id}/reject", json={"comment": comment}
    )
    assert response.status_code == 422
    assert (await stage.version(version_id)).status == "in_review"


@pytest.mark.parametrize(("decision", "body"), [("approve", APPROVE), ("reject", REJECT)])
async def test_only_the_reviewer_holding_the_claim_decides(
    stage: Stage, decision: str, body: dict[str, Any]
) -> None:
    """没认领、自己的认领过期了、别人在审，都下不了结论。"""
    cases = {
        "unclaimed": ({}, "REVIEW_NOT_CLAIMED"),
        "expired": (_claimed_by(stage.reviewer, minutes=-1), "REVIEW_NOT_CLAIMED"),
        "taken": (_claimed_by(stage.colleague), "REVIEW_CLAIMED"),
    }
    for name, (claim, code) in cases.items():
        async with stage.api.db() as session, session.begin():
            package = await add_package(session, stage.publisher, f"com.example/{name}")
            version = await add_version(session, package, status=VersionStatus.IN_REVIEW, **claim)
        response = await stage.reviewer.http.post(f"/reviews/{version.id}/{decision}", json=body)
        assert (response.status_code, response.json()["code"]) == (409, code)
        assert (await stage.version(version.id)).status == "in_review"
    assert (await _reviews(stage), await stage.jobs()) == ([], [])


@pytest.mark.parametrize(("decision", "body"), [("approve", APPROVE), ("reject", REJECT)])
async def test_only_versions_in_review_can_be_decided(
    stage: Stage, decision: str, body: dict[str, Any]
) -> None:
    version_id = await _seed(stage, VersionStatus.SIGNING)
    response = await stage.reviewer.http.post(f"/reviews/{version_id}/{decision}", json=body)
    assert (response.status_code, response.json()["code"]) == (409, "VERSION_NOT_IN_REVIEW")
    missing = await stage.reviewer.http.post(f"/reviews/ver_{'0' * 32}/{decision}", json=body)
    assert (missing.status_code, missing.json()["code"]) == (404, "VERSION_NOT_FOUND")
    denied = await stage.events(f"version.{decision}")
    assert [(event.target_id, event.error_code) for event in denied] == [
        (f"{FUNCTION_ID}@1.0.0", "VERSION_NOT_IN_REVIEW"),
        (None, "VERSION_NOT_FOUND"),
    ]


async def test_only_one_of_two_simultaneous_decisions_counts(stage: Stage) -> None:
    """同一个人在两个页面上同时点通过和驳回，后到的落空。"""
    version_id = await _seed(stage, **_claimed_by(stage.reviewer))
    responses = await asyncio.gather(
        stage.reviewer.http.post(f"/reviews/{version_id}/approve", json=APPROVE),
        stage.reviewer.http.post(f"/reviews/{version_id}/reject", json=REJECT),
    )
    assert Counter(response.status_code for response in responses) == {200: 1, 409: 1}
    (review,) = await _reviews(stage)
    expected = {"approve": "signing", "reject": "rejected"}[review.decision]
    assert (await stage.version(version_id)).status == expected


@pytest.mark.parametrize("status", [VersionStatus.IN_REVIEW, VersionStatus.REJECTED])
async def test_recheck_starts_over(stage: Stage, status: VersionStatus) -> None:
    """上次检查的结果都清掉：新的检查没通过之前，看不了文件，也不算数。"""
    claim = _claimed_by(stage.reviewer) if status is VersionStatus.IN_REVIEW else {}
    version_id = await _seed(stage, status, inspected=True, **claim)
    async with stage.api.db() as session, session.begin():
        session.add(
            CheckReportTable(
                version_id=version_id,
                position=0,
                checker="structure",
                checker_version="1",
                result=CheckResult.PASSED.value,
            )
        )
    response = await stage.reviewer.http.post(f"/reviews/{version_id}/recheck")
    assert (response.status_code, response.json()["status"]) == (202, "checking"), response.text
    row = await stage.version(version_id)
    assert (row.manifest, row.risk, row.permissions, row.permissions_sha256) == (None,) * 4
    assert (row.review_reasons, row.claimed_by) == ([], None)
    detail = (await stage.owner.http.get(f"/packages/{FUNCTION_ID}/versions/1.0.0")).json()
    assert detail["checks"] == [], "跑着的时候不再给人看上次的报告"
    assert await stage.jobs() == [("check_version", {"version_id": version_id}, PRIORITY_NORMAL)]
    (event,) = await stage.events("version.recheck")
    assert (event.outcome, event.target_id) == ("success", f"{FUNCTION_ID}@1.0.0")


REVOKE = {"reason": "malicious", "note": "示例说明"}


@pytest.mark.security
@pytest.mark.parametrize(
    ("path", "body", "reasons"),
    [
        ("/reviews/{version_id}/reject", REJECT, ["previously_rejected"]),
        (f"/packages/{FUNCTION_ID}/revoke", REVOKE, ["previously_rejected"]),
        ("/publishers/example/revoke", REVOKE, ["publisher_disabled", "previously_rejected"]),
    ],
    ids=["rejected", "package-revoked", "publisher-revoked"],
)
async def test_recheck_goes_back_to_a_reviewer(
    stage: Stage, job_context: JobContext, path: str, body: dict[str, str], reasons: list[str]
) -> None:
    """仓库人员驳回过的，risk 策略下重新检查通过了也不能直接签名。"""
    package = function_package()
    async with stage.api.db() as session, session.begin():
        publisher = await session.get_one(PublisherTable, stage.publisher.id)
        publisher.first_approved_at = utcnow()
        version = await add_version(
            session,
            await add_package(session, publisher),
            status=VersionStatus.IN_REVIEW,
            artifact=(job_context.storage, package),
            **_claimed_by(stage.admin),
        )
    refused = await stage.admin.http.post(path.format(version_id=version.id), json=body)
    assert refused.is_success, refused.text
    assert (await stage.version(version.id)).status == "rejected"
    recheck = await stage.admin.http.post(f"/reviews/{version.id}/recheck")
    assert recheck.status_code == 202, recheck.text

    risk = job_context.settings.model_copy(update={"review_policy": "risk"})
    ctx = replace(job_context, checker=FakeCheckRunner(complete_report(package)), settings=risk)
    await handle_check_version(ctx, JobRun({"version_id": version.id}, 1, False))
    row = await stage.version(version.id)
    assert (row.status, row.review_reasons) == ("in_review", reasons)


async def test_recheck_is_refused_when_it_would_undo_something(stage: Stage) -> None:
    """已经在流程后面的、别人正在审的、版本号已经重新上传过的，都不能重新检查。"""
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        published = await add_version(session, package, "1.0.0")
        busy = await add_version(
            session, package, "1.1.0", VersionStatus.IN_REVIEW, **_claimed_by(stage.colleague)
        )
        replaced = await add_version(session, package, "1.2.0", VersionStatus.REJECTED)
        await add_version(session, package, "1.2.0", VersionStatus.REJECTED)
    for version, code in (
        (published, "VERSION_STATUS_INVALID"),
        (busy, "REVIEW_CLAIMED"),
        (replaced, "VERSION_EXISTS"),
    ):
        response = await stage.reviewer.http.post(f"/reviews/{version.id}/recheck")
        assert (response.status_code, response.json()["code"]) == (409, code)
        assert (await stage.version(version.id)).status == version.status
    assert await stage.jobs() == []
