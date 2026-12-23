"""吊销一个版本、一个包、一个发布者（docs/design/store-v1.md 4.8）。"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import VersionStatus
from app.ids import utcnow
from app.jobs.queue import PRIORITY_URGENT, enqueue_publish
from app.packages.tables import PackageVersionTable
from app.publishers.tables import PublisherTable
from app.review.schemas import ChecklistItem
from app.review.tables import ReviewTable
from tests.conftest import StoreApi
from tests.support.packages import FUNCTION_ID
from tests.support.stage import Stage, set_stage
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration
SECOND_ID = "com.example/clock"
OTHER_ID = "com.other/clock"
BODY = {"reason": "vulnerability", "note": " 依赖有漏洞 "}
URGENT_JOB = ("publish_changes", {}, PRIORITY_URGENT)
# 吊销整个包、整个发布者以后，每种状态的版本变成什么：(status, pending_status)
AFTER = {
    "checking": ("rejected", None),
    "rejected": ("rejected", None),
    "in_review": ("rejected", None),
    "signing": ("signing", "revoked"),
    "published": ("published", "revoked"),
    "withdrawn": ("withdrawn", "revoked"),
    "revoked": ("revoked", None),
}


@pytest.fixture
async def stage(api: StoreApi) -> Stage:
    return await set_stage(api)


async def _add_every_status(
    stage: Stage, session: AsyncSession, publisher: PublisherTable, package_id: str
) -> None:
    package = await add_package(session, publisher, package_id)
    claim = {
        "claimed_by": stage.colleague.account.id,
        "claimed_until": utcnow() + timedelta(minutes=5),
    }
    for minor, status in enumerate(VersionStatus):
        columns = claim if status is VersionStatus.IN_REVIEW else {}
        await add_version(session, package, f"1.{minor}.0", status, **columns)


async def _states(stage: Stage, package_id: str) -> dict[str, tuple[str, str | None]]:
    """按 1.0.0、1.1.0 … 对回原来的状态。"""
    table = PackageVersionTable
    async with stage.api.db() as session:
        rows = await session.scalars(
            select(table).where(table.package_id == package_id).order_by(table.id)
        )
        names = [status.value for status in VersionStatus]
        found = {
            name: (row.status, row.pending_status) for name, row in zip(names, rows, strict=True)
        }
    return found


UNTOUCHED = {status.value: (status.value, None) for status in VersionStatus}


@pytest.mark.parametrize(
    ("status", "pending"),
    [
        (VersionStatus.SIGNING, None),
        (VersionStatus.PUBLISHED, None),
        (VersionStatus.WITHDRAWN, None),
        # 等着撤回、恢复的直接盖掉
        (VersionStatus.PUBLISHED, "withdrawn"),
        (VersionStatus.WITHDRAWN, "published"),
    ],
)
async def test_revoking_a_version_is_submitted_first_in_line(
    stage: Stage, status: VersionStatus, pending: str | None
) -> None:
    """只写 pending_status 和原因；发布任务排到最前面，原来排着的也提前。"""
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        version = await add_version(session, package, status=status, pending_status=pending)
        neighbour = await add_version(session, package, "1.0.1")
        await enqueue_publish(session)
    response = await stage.reviewer.http.post(
        f"/packages/{FUNCTION_ID}/versions/1.0.0/revoke", json=BODY
    )
    assert response.status_code == 202
    assert response.json() == {"versions": 1, "rejected": 0}
    row = await stage.version(version.id)
    assert (row.status, row.pending_status, row.revoked_at) == (status.value, "revoked", None)
    assert (row.revoked_reason, row.revoked_note) == ("vulnerability", "依赖有漏洞")
    assert row.revoked_by == stage.reviewer.account.id
    assert (await stage.version(neighbour.id)).pending_status is None
    assert await stage.jobs() == [URGENT_JOB]
    (event,) = await stage.events("version.revoke")
    assert (event.outcome, event.target_id) == ("success", f"{FUNCTION_ID}@1.0.0")
    assert event.summary == {
        "reason": "vulnerability",
        "note": "依赖有漏洞",
        "versions": 1,
        "rejected": 0,
    }


@pytest.mark.parametrize(
    "status",
    [
        VersionStatus.CHECKING,
        VersionStatus.REJECTED,
        VersionStatus.IN_REVIEW,
        VersionStatus.REVOKED,
    ],
)
async def test_versions_that_never_shipped_cannot_be_revoked_one_by_one(
    stage: Stage, status: VersionStatus
) -> None:
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        version = await add_version(session, package, status=status)
    response = await stage.reviewer.http.post(
        f"/packages/{FUNCTION_ID}/versions/1.0.0/revoke", json=BODY
    )
    assert (response.status_code, response.json()["code"]) == (409, "VERSION_STATUS_INVALID")
    row = await stage.version(version.id)
    assert (row.status, row.pending_status) == (status.value, None)
    assert await stage.jobs() == []
    (event,) = await stage.events("version.revoke")
    assert (event.outcome, event.error_code) == ("denied", "VERSION_STATUS_INVALID")


async def test_revoking_a_package_covers_every_version(stage: Stage) -> None:
    """没走完流程的直接驳回，认领也清掉；同一个发布者的别的包不动。"""
    async with stage.api.db() as session, session.begin():
        await _add_every_status(stage, session, stage.publisher, FUNCTION_ID)
        await _add_every_status(stage, session, stage.publisher, SECOND_ID)
    response = await stage.reviewer.http.post(f"/packages/{FUNCTION_ID}/revoke", json=BODY)
    assert response.status_code == 202, response.text
    assert response.json() == {"versions": 3, "rejected": 2}
    assert await _states(stage, FUNCTION_ID) == AFTER
    assert await _states(stage, SECOND_ID) == UNTOUCHED
    async with stage.api.db() as session:
        claims = await session.scalars(
            select(PackageVersionTable.claimed_by).where(
                PackageVersionTable.package_id == FUNCTION_ID
            )
        )
        assert set(claims) == {None}
        publisher = await session.get_one(PublisherTable, stage.publisher.id)
        assert publisher.status == "active"
    assert await stage.jobs() == [URGENT_JOB]
    (event,) = await stage.events("package.revoke")
    assert ((event.target_type, event.target_id), event.outcome) == (
        ("package", FUNCTION_ID),
        "success",
    )
    assert (event.summary["versions"], event.summary["rejected"]) == (3, 2)


async def test_versions_rejected_by_a_revocation_say_why(stage: Stage) -> None:
    """没走完流程的跟着驳回，也留一条审核记录：发布者看得到原因，重新检查时也知道是人驳回的。"""
    async with stage.api.db() as session, session.begin():
        await _add_every_status(stage, session, stage.publisher, FUNCTION_ID)
    await stage.reviewer.http.post(f"/packages/{FUNCTION_ID}/revoke", json=BODY)
    async with stage.api.db() as session:
        rows = await session.execute(
            select(PackageVersionTable.version, ReviewTable)
            .join(ReviewTable, ReviewTable.version_id == PackageVersionTable.id)
            .order_by(PackageVersionTable.id)
        )
        found = [(version, row.decision, row.comment, row.reviewer_id) for version, row in rows]
    reviewer = stage.reviewer.account.id
    assert found == [
        ("1.0.0", "reject", "依赖有漏洞", reviewer),
        ("1.2.0", "reject", "依赖有漏洞", reviewer),
    ], "检查中的和待审核的；早就驳回的 1.1.0 不动"


async def test_revoking_a_publisher_covers_every_package_and_disables_it(stage: Stage) -> None:
    async with stage.api.db() as session, session.begin():
        await _add_every_status(stage, session, stage.publisher, FUNCTION_ID)
        await _add_every_status(stage, session, stage.publisher, SECOND_ID)
        await _add_every_status(stage, session, stage.other, OTHER_ID)
    response = await stage.admin.http.post("/publishers/example/revoke", json=BODY)
    assert response.status_code == 202, response.text
    assert response.json() == {"versions": 6, "rejected": 4}
    assert await _states(stage, FUNCTION_ID) == AFTER
    assert await _states(stage, SECOND_ID) == AFTER
    assert await _states(stage, OTHER_ID) == UNTOUCHED
    async with stage.api.db() as session:
        statuses = {row.name: row.status for row in await session.scalars(select(PublisherTable))}
    assert statuses == {"example": "disabled", "other": "active"}
    assert await stage.jobs() == [URGENT_JOB]
    (event,) = await stage.events("publisher.revoke")
    assert ((event.target_type, event.target_id), event.outcome) == (
        ("publisher", stage.publisher.id),
        "success",
    )
    # 停用以后，它的人改不了东西
    refused = await stage.owner.http.post(f"/packages/{SECOND_ID}/versions/1.4.0/withdraw")
    assert refused.json()["code"] == "PUBLISHER_DISABLED"


async def test_reviewers_cannot_revoke_a_whole_publisher(stage: Stage) -> None:
    """它会顺带停用发布者，停用发布者只有仓库管理员能做。"""
    response = await stage.reviewer.http.post("/publishers/example/revoke", json=BODY)
    assert (response.status_code, response.json()["code"]) == (403, "PERMISSION_DENIED")
    async with stage.api.db() as session:
        statuses = set(await session.scalars(select(PublisherTable.status)))
    assert statuses == {"active"}
    assert await stage.jobs() == []


async def test_no_publish_job_when_nothing_ever_shipped(stage: Stage) -> None:
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        version = await add_version(session, package, status=VersionStatus.CHECKING)
    response = await stage.reviewer.http.post(f"/packages/{FUNCTION_ID}/revoke", json=BODY)
    assert response.json() == {"versions": 0, "rejected": 1}
    assert (await stage.version(version.id)).status == "rejected"
    assert await stage.jobs() == []


async def test_statements_do_not_grow_with_the_number_of_versions(stage: Stage) -> None:
    async def statements(name: str) -> int:
        with stage.counting_statements() as log:
            response = await stage.admin.http.post(f"/publishers/{name}/revoke", json=BODY)
        assert response.status_code == 202
        return len(log)

    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.other, OTHER_ID)
        await add_version(session, package, "1.0.0")
        await add_version(session, package, "2.0.0", VersionStatus.CHECKING)
        for index in range(5):
            package = await add_package(session, stage.publisher, f"com.example/tool-{index}")
            for minor in range(3):
                await add_version(session, package, f"1.{minor}.0")
                await add_version(session, package, f"2.{minor}.0", VersionStatus.CHECKING)
    assert await statements("example") == await statements("other")


async def test_revocation_never_misses_a_version_being_approved(stage: Stage) -> None:
    """通过和吊销整个包同时来：谁先谁后都行，但不会留下一个等着签名、又没被吊销的版本。"""
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        version = await add_version(
            session,
            package,
            status=VersionStatus.IN_REVIEW,
            claimed_by=stage.reviewer.account.id,
            claimed_until=utcnow() + timedelta(minutes=5),
        )
    checklist = {"checklist": [item.value for item in ChecklistItem]}
    approved, revoked = await asyncio.gather(
        stage.reviewer.http.post(f"/reviews/{version.id}/approve", json=checklist),
        stage.colleague.http.post(f"/packages/{FUNCTION_ID}/revoke", json=BODY),
    )
    assert revoked.status_code == 202
    row = await stage.version(version.id)
    if approved.status_code == 200:
        assert (row.status, row.pending_status) == ("signing", "revoked")
        assert revoked.json() == {"versions": 1, "rejected": 0}
    else:
        assert approved.json()["code"] == "VERSION_NOT_IN_REVIEW"
        assert (row.status, row.pending_status) == ("rejected", None)
        assert revoked.json() == {"versions": 0, "rejected": 1}


@pytest.mark.parametrize(
    ("path", "code"),
    [
        (f"/packages/{FUNCTION_ID}/versions/1.0.0/revoke", "PACKAGE_NOT_FOUND"),
        (f"/packages/{FUNCTION_ID}/revoke", "PACKAGE_NOT_FOUND"),
        ("/publishers/nobody/revoke", "PUBLISHER_NOT_FOUND"),
        (f"/publishers/{'a' * 300}/revoke", "PUBLISHER_NOT_FOUND"),
    ],
)
async def test_missing_targets(stage: Stage, path: str, code: str) -> None:
    response = await stage.admin.http.post(path, json=BODY)
    assert (response.status_code, response.json()["code"]) == (404, code)


@pytest.mark.parametrize(
    "body",
    [
        {"reason": "other"},
        {"reason": "other", "note": "  "},
        {"reason": "other", "note": "长" * 501},
        {"reason": "other", "note": "空\x00字符"},
        {"reason": "不喜欢", "note": "说明"},
    ],
)
async def test_reason_and_note_are_required(stage: Stage, body: dict[str, Any]) -> None:
    async with stage.api.db() as session, session.begin():
        await add_version(session, await add_package(session, stage.publisher))
    response = await stage.reviewer.http.post(f"/packages/{FUNCTION_ID}/revoke", json=body)
    assert response.status_code == 422
    assert await stage.jobs() == []
