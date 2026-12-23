"""撤回与恢复：谁能做、什么状态能做、只写 pending_status（docs/design/store-v1.md 4.5、4.8）。"""

from __future__ import annotations

import asyncio
from collections import Counter

import pytest

from app.enums import ActiveStatus, VersionStatus
from app.jobs.queue import PRIORITY_NORMAL
from app.publishers.tables import PublisherTable
from tests.conftest import StoreApi
from tests.support.packages import FUNCTION_ID
from tests.support.stage import Stage, set_stage
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration
VERSION_URL = f"/packages/{FUNCTION_ID}/versions/1.0.0"
TARGET = ("version", f"{FUNCTION_ID}@1.0.0")
PUBLISH_JOB = ("publish_changes", {}, PRIORITY_NORMAL)


@pytest.fixture
async def stage(api: StoreApi) -> Stage:
    return await set_stage(api)


async def _seed(stage: Stage, status: VersionStatus, **columns: object) -> str:
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        version = await add_version(session, package, status=status, **columns)
    return version.id


@pytest.mark.parametrize("role", ["owner", "reviewer"])
@pytest.mark.parametrize(
    ("action", "before", "pending"),
    [
        ("withdraw", VersionStatus.PUBLISHED, "withdrawn"),
        ("restore", VersionStatus.WITHDRAWN, "published"),
    ],
)
async def test_change_is_submitted_and_waits_for_the_metadata(
    stage: Stage, role: str, action: str, before: VersionStatus, pending: str
) -> None:
    """发布者和仓库人员都能做；status 不动，等 publish_changes 任务来改。"""
    version_id = await _seed(stage, before)
    caller = getattr(stage, role)
    response = await caller.http.post(f"{VERSION_URL}/{action}")
    assert response.status_code == 202, response.text
    body = response.json()
    assert (body["status"], body["pending_status"]) == (before.value, pending)
    row = await stage.version(version_id)
    assert (row.status, row.pending_status, row.withdrawn_at) == (before.value, pending, None)
    assert row.withdrawn_by == (caller.account.id if action == "withdraw" else None)
    assert await stage.jobs() == [PUBLISH_JOB]
    (event,) = await stage.events(f"version.{action}")
    assert ((event.target_type, event.target_id), event.outcome) == (TARGET, "success")
    assert event.actor_id == caller.account.id


@pytest.mark.parametrize("action", ["withdraw", "restore"])
async def test_wrong_status_is_refused(stage: Stage, action: str) -> None:
    allowed = VersionStatus.PUBLISHED if action == "withdraw" else VersionStatus.WITHDRAWN
    statuses = [status for status in VersionStatus if status is not allowed]
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        for minor, status in enumerate(statuses):
            await add_version(session, package, f"1.{minor}.0", status)
    for minor, status in enumerate(statuses):
        url = f"/packages/{FUNCTION_ID}/versions/1.{minor}.0/{action}"
        response = await stage.owner.http.post(url)
        assert (response.status_code, response.json()["code"]) == (409, "VERSION_STATUS_INVALID"), (
            status
        )
    assert await stage.jobs() == []


@pytest.mark.parametrize("action", ["withdraw", "restore"])
async def test_nothing_changes_while_the_last_change_is_unpublished(
    stage: Stage, action: str
) -> None:
    version_id = await _seed(
        stage, VersionStatus.PUBLISHED, pending_status=VersionStatus.WITHDRAWN.value
    )
    response = await stage.owner.http.post(f"{VERSION_URL}/{action}")
    assert (response.status_code, response.json()["code"]) == (409, "VERSION_BUSY")
    assert (await stage.version(version_id)).pending_status == "withdrawn"
    (event,) = await stage.events(f"version.{action}")
    assert (event.outcome, event.error_code, event.target_id) == (
        "denied",
        "VERSION_BUSY",
        TARGET[1],
    )


async def test_two_withdrawals_at_once_submit_one_change(stage: Stage) -> None:
    await _seed(stage, VersionStatus.PUBLISHED)
    calls = [
        caller.http.post(f"{VERSION_URL}/withdraw") for caller in (stage.owner, stage.reviewer)
    ]
    responses = await asyncio.gather(*calls)
    assert Counter(response.status_code for response in responses) == {202: 1, 409: 1}
    assert len(await stage.events("version.withdraw")) == 2


@pytest.mark.security
async def test_disabled_publisher_cannot_change_versions_but_staff_can(stage: Stage) -> None:
    version_id = await _seed(stage, VersionStatus.PUBLISHED)
    async with stage.api.db() as session, session.begin():
        publisher = await session.get_one(PublisherTable, stage.publisher.id)
        publisher.status = ActiveStatus.DISABLED.value
    refused = await stage.owner.http.post(f"{VERSION_URL}/withdraw")
    assert (refused.status_code, refused.json()["code"]) == (403, "PUBLISHER_DISABLED")
    assert (await stage.version(version_id)).pending_status is None
    assert (await stage.reviewer.http.post(f"{VERSION_URL}/withdraw")).status_code == 202


@pytest.mark.security
@pytest.mark.parametrize("action", ["withdraw", "restore"])
async def test_other_publishers_cannot_touch_the_version(stage: Stage, action: str) -> None:
    version_id = await _seed(stage, VersionStatus.PUBLISHED)
    response = await stage.stranger.http.post(f"{VERSION_URL}/{action}")
    assert (response.status_code, response.json()["code"]) == (404, "PACKAGE_NOT_FOUND")
    assert (await stage.version(version_id)).pending_status is None
    assert await stage.jobs() == []
    (event,) = await stage.events(f"version.{action}")
    assert (event.actor_id, event.error_code) == (stage.stranger.account.id, "PACKAGE_NOT_FOUND")
