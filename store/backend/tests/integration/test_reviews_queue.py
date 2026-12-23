"""审核队列、认领，以及谁进得来（docs/design/store-v1.md 4.2、4.7）。"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import update

from app.enums import ReviewReason, VersionStatus
from app.ids import utcnow
from app.packages.tables import PackageVersionTable
from tests.conftest import StoreApi
from tests.support.packages import FUNCTION_ID
from tests.support.stage import Stage, set_stage
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration
MISSING_ID = "ver_" + "0" * 32
DAY = datetime(2026, 12, 1, tzinfo=UTC)
REVOKE_BODY = {"reason": "other", "note": "测试"}


@pytest.fixture
async def stage(api: StoreApi) -> Stage:
    return await set_stage(api)


async def _waiting(stage: Stage, *numbers: str, **columns: Any) -> list[str]:
    """待审核的版本，按给的先后上传。"""
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        rows = [
            await add_version(
                session,
                package,
                number,
                VersionStatus.IN_REVIEW,
                review_reasons=[ReviewReason.POLICY.value],
                **({"created_at": DAY + timedelta(minutes=index)} | columns),
            )
            for index, number in enumerate(numbers)
        ]
    return [row.id for row in rows]


async def test_queue_lists_waiting_versions_oldest_first(stage: Stage) -> None:
    first, second = await _waiting(stage, "2.0.0", "1.0.0")
    async with stage.api.db() as session, session.begin():
        others = await add_package(session, stage.other, "com.other/clock")
        for minor, status in enumerate(VersionStatus):
            if status is not VersionStatus.IN_REVIEW:
                await add_version(session, others, f"1.{minor}.0", status)
    await stage.colleague.http.post(f"/reviews/{second}/claim")
    page = (await stage.reviewer.http.get("/reviews")).json()
    assert ([item["version_id"] for item in page["items"]], page["total"]) == ([first, second], 2)
    item = page["items"][0]
    assert (item["package"]["id"], item["package"]["publisher"]["name"]) == (FUNCTION_ID, "example")
    assert (item["version"], item["risk"], item["reasons"]) == ("2.0.0", "L0", ["policy"])
    assert item["claim"] is None
    # 别人正在审的也列出来，看得到是谁
    assert page["items"][1]["claim"]["account"]["id"] == stage.colleague.account.id


async def test_queue_pages_without_gaps_when_times_are_equal(stage: Stage) -> None:
    expected = await _waiting(stage, "1.0.0", "1.1.0", "1.2.0", created_at=DAY)
    seen: list[str] = []
    cursor = None
    for more in (True, True, False):
        params = {"limit": 1} | ({"cursor": cursor} if cursor else {})
        page = (await stage.reviewer.http.get("/reviews", params=params)).json()
        assert (page["has_more"], page["total"]) == (more, 3)
        seen += [item["version_id"] for item in page["items"]]
        cursor = page["next_cursor"]
    assert seen == expected


async def test_claim_holds_the_version_for_the_configured_time(stage: Stage) -> None:
    (version_id,) = await _waiting(stage, "1.0.0")
    before = utcnow()
    response = await stage.reviewer.http.post(f"/reviews/{version_id}/claim")
    assert response.status_code == 200, response.text
    claim = response.json()["claim"]
    assert claim["account"] == {"id": stage.reviewer.account.id, "display_name": "审核员"}
    length = datetime.fromisoformat(claim["until"]) - before
    minutes = stage.api.settings.review_claim_minutes
    assert timedelta(minutes=minutes) <= length < timedelta(minutes=minutes + 1)
    (event,) = await stage.events("version.claim")
    assert (event.outcome, event.target_id) == ("success", f"{FUNCTION_ID}@1.0.0")


async def test_claim_can_be_renewed_but_not_taken_until_it_expires(stage: Stage) -> None:
    (version_id,) = await _waiting(stage, "1.0.0")
    url = f"/reviews/{version_id}/claim"
    first = (await stage.reviewer.http.post(url)).json()["claim"]["until"]
    taken = await stage.colleague.http.post(url)
    assert (taken.status_code, taken.json()["code"]) == (409, "REVIEW_CLAIMED")
    renewed = (await stage.reviewer.http.post(url)).json()["claim"]["until"]
    assert datetime.fromisoformat(renewed) > datetime.fromisoformat(first)

    async with stage.api.db() as session, session.begin():
        expired = utcnow() - timedelta(seconds=1)
        await session.execute(update(PackageVersionTable).values(claimed_until=expired))
    response = await stage.colleague.http.post(url)
    assert response.json()["claim"]["account"]["id"] == stage.colleague.account.id


async def test_only_one_of_two_simultaneous_claims_wins(stage: Stage) -> None:
    (version_id,) = await _waiting(stage, "1.0.0")
    callers = (stage.reviewer, stage.colleague)
    responses = await asyncio.gather(
        *[caller.http.post(f"/reviews/{version_id}/claim") for caller in callers]
    )
    assert Counter(response.status_code for response in responses) == {200: 1, 409: 1}
    winner = next(
        caller.account.id
        for caller, response in zip(callers, responses, strict=True)
        if response.status_code == 200
    )
    assert (await stage.version(version_id)).claimed_by == winner


async def test_only_versions_in_review_can_be_claimed(stage: Stage) -> None:
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        checking = await add_version(session, package, status=VersionStatus.CHECKING)
    response = await stage.reviewer.http.post(f"/reviews/{checking.id}/claim")
    assert (response.status_code, response.json()["code"]) == (409, "VERSION_NOT_IN_REVIEW")
    for version_id in (MISSING_ID, "ver_x", "%0A", "1" * 300):
        response = await stage.reviewer.http.post(f"/reviews/{version_id}/claim")
        assert (response.status_code, response.json()["code"]) == (404, "VERSION_NOT_FOUND")


@pytest.mark.security
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/reviews", None),
        ("POST", "/reviews/{id}/claim", None),
        ("POST", "/reviews/{id}/approve", {"checklist": []}),
        ("POST", "/reviews/{id}/reject", {"comment": "不行"}),
        ("POST", "/reviews/{id}/recheck", None),
        ("POST", f"/packages/{FUNCTION_ID}/versions/1.0.0/revoke", REVOKE_BODY),
        ("POST", f"/packages/{FUNCTION_ID}/revoke", REVOKE_BODY),
        ("POST", "/publishers/example/revoke", REVOKE_BODY),
    ],
)
async def test_publisher_accounts_cannot_review_or_revoke(
    stage: Stage, method: str, path: str, body: dict[str, Any] | None
) -> None:
    """自己的包、别人的包都一样 403，什么都没变；没登录的 401。"""
    (version_id,) = await _waiting(stage, "1.0.0")
    url = path.format(id=version_id)
    for caller in (stage.owner, stage.stranger):
        response = await caller.http.request(method, url, json=body)
        assert (response.status_code, response.json()["code"]) == (403, "PERMISSION_DENIED")
    assert (await stage.api.anonymous().request(method, url, json=body)).status_code == 401
    row = await stage.version(version_id)
    assert (row.status, row.claimed_by, row.pending_status) == ("in_review", None, None)
    assert await stage.jobs() == []
    assert len(await stage.events("access.denied")) == 2
