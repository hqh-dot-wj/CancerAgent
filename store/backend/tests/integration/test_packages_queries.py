"""包列表、包详情、版本详情，以及谁看得到（docs/design/store-v1.md 4.2、4.5、4.9）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.enums import CheckResult, PackageType, ReviewDecision, ReviewReason, VersionStatus
from app.ids import utcnow
from app.packages.tables import CheckReportTable
from app.pagination import encode_cursor
from app.review.tables import ReviewTable
from tests.conftest import StoreApi
from tests.support.packages import FUNCTION_ID
from tests.support.stage import Stage, set_stage
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration
OTHER_ID = "com.other/clock"
VERSION_URL = f"/packages/{FUNCTION_ID}/versions/1.0.0"


@pytest.fixture
async def stage(api: StoreApi) -> Stage:
    return await set_stage(api)


async def _list(caller: Any, **params: Any) -> dict[str, Any]:
    response = await caller.http.get("/packages", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def _ids(caller: Any, **params: Any) -> list[str]:
    return [item["id"] for item in (await _list(caller, **params))["items"]]


@pytest.mark.security
async def test_publishers_only_list_their_own_packages(stage: Stage) -> None:
    async with stage.api.db() as session, session.begin():
        await add_package(session, stage.publisher)
        await add_package(session, stage.other, OTHER_ID)
    assert await _ids(stage.owner) == [FUNCTION_ID]
    assert await _ids(stage.stranger) == [OTHER_ID]
    # 按别的发布者筛，也看不到它的包
    page = await _list(stage.owner, publisher="other")
    assert (page["items"], page["total"]) == ([], 0)
    assert set(await _ids(stage.reviewer)) == {FUNCTION_ID, OTHER_ID}
    assert await _ids(stage.reviewer, publisher="other") == [OTHER_ID]


@pytest.mark.security
@pytest.mark.parametrize(
    "path",
    [
        "",
        "/versions/1.0.0",
        "/versions/1.0.0/files",
        "/versions/1.0.0/file?path=README.md",
        "/versions/1.0.0/changes",
        "/versions/1.0.0/diff?path=README.md",
    ],
)
async def test_other_publishers_packages_look_missing(stage: Stage, path: str) -> None:
    """别人的包和不存在的包，回的东西一模一样；没登录的 401。"""
    async with stage.api.db() as session, session.begin():
        await add_version(session, await add_package(session, stage.publisher))
    theirs = await stage.stranger.http.get(f"/packages/{FUNCTION_ID}{path}")
    missing = await stage.stranger.http.get(f"/packages/com.example/no-such-tool{path}")
    assert (theirs.status_code, theirs.json()["code"]) == (404, "PACKAGE_NOT_FOUND")
    varying = ("instance", "request_id")
    bodies = [
        {key: value for key, value in response.json().items() if key not in varying}
        for response in (theirs, missing)
    ]
    assert bodies[0] == bodies[1]
    anonymous = await stage.api.anonymous().get(f"/packages/{FUNCTION_ID}{path}")
    assert anonymous.status_code == 401


async def test_latest_is_the_last_upload_and_status_filters_by_it(stage: Stage) -> None:
    """最近一次上传的不一定是版本号最高的；按状态筛的就是它的状态。"""
    async with stage.api.db() as session, session.begin():
        first = await add_package(session, stage.publisher)
        await add_version(session, first, "2.0.0")
        patch = await add_version(session, first, "1.0.1", VersionStatus.IN_REVIEW)
        second = await add_package(session, stage.publisher, "com.example/clock")
        await add_version(session, second, "0.1.0")
        await add_package(session, stage.publisher, "com.example/empty")
    items = {item["id"]: item for item in (await _list(stage.owner))["items"]}
    latest = items[FUNCTION_ID]["latest"]
    assert (latest["id"], latest["version"], latest["status"]) == (patch.id, "1.0.1", "in_review")
    assert items["com.example/empty"]["latest"] is None
    assert await _ids(stage.owner, status="in_review") == [FUNCTION_ID]
    page = await _list(stage.owner, status="published")
    assert ([item["id"] for item in page["items"]], page["total"]) == (["com.example/clock"], 1)


async def test_search_and_type_filter(stage: Stage) -> None:
    """包 ID 和显示名都搜，不分大小写；% 和 _ 只是普通字符。"""
    async with stage.api.db() as session, session.begin():
        await add_package(session, stage.publisher, "com.example/clock", display_name="Clock 100%")
        await add_package(
            session,
            stage.publisher,
            "com.example/weekly",
            package_type=PackageType.SKILL,
            display_name="写周报",
        )
    assert await _ids(stage.owner, q="CLO") == ["com.example/clock"]
    assert await _ids(stage.owner, q="周报") == ["com.example/weekly"]
    assert await _ids(stage.owner, q="0%") == ["com.example/clock"]
    assert await _ids(stage.owner, q="_") == []
    assert await _ids(stage.owner, type="skill") == ["com.example/weekly"]


async def test_pages_run_newest_first_without_gaps_or_repeats(stage: Stage) -> None:
    """有两个包的时间一样，翻页也不漏不重。"""
    day = datetime(2026, 12, 1, tzinfo=UTC)
    updated = [day, day + timedelta(days=1), day + timedelta(days=1), day + timedelta(days=2), day]
    async with stage.api.db() as session, session.begin():
        for index, at in enumerate(updated):
            package = await add_package(session, stage.publisher, f"com.example/tool-{index}")
            package.updated_at = at
    seen: list[str] = []
    cursor = None
    for more in (True, True, False):
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = await _list(stage.owner, **params)
        assert (page["total"], page["has_more"]) == (5, more)
        seen += [item["id"].removeprefix("com.example/tool-") for item in page["items"]]
        cursor = page["next_cursor"]
    assert seen == ["3", "2", "1", "4", "0"]
    assert cursor is None


@pytest.mark.parametrize(
    "cursor",
    [
        "不是游标",
        encode_cursor("昨天", "x"),
        encode_cursor("", ""),
        encode_cursor("2026-12-01T00:00:00+00:00", "\x00"),
    ],
)
async def test_broken_cursor_is_a_bad_request(stage: Stage, cursor: str) -> None:
    for caller, path in ((stage.owner, "/packages"), (stage.reviewer, "/reviews")):
        response = await caller.http.get(path, params={"cursor": cursor})
        assert (response.status_code, response.json()["code"]) == (400, "INVALID_CURSOR")


async def test_listing_does_not_query_row_by_row(stage: Stage) -> None:
    async def statements() -> int:
        with stage.counting_statements() as log:
            await _list(stage.owner)
        return len(log)

    async with stage.api.db() as session, session.begin():
        await add_version(session, await add_package(session, stage.publisher))
    single = await statements()
    async with stage.api.db() as session, session.begin():
        for index in range(8):
            package = await add_package(session, stage.publisher, f"com.example/tool-{index}")
            await add_version(session, package)
    assert await statements() == single


async def test_package_detail_keeps_the_last_upload_of_each_number(stage: Stage) -> None:
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        await add_version(session, package, "1.0.0", VersionStatus.REJECTED)
        again = await add_version(session, package, "1.0.0", uploaded_by=stage.owner.account.id)
        newer = await add_version(session, package, "1.1.0", VersionStatus.CHECKING)
    response = await stage.owner.http.get(f"/packages/{FUNCTION_ID}")
    versions = response.json()["versions"]
    assert [(item["id"], item["status"]) for item in versions] == [
        (newer.id, "checking"),
        (again.id, "published"),
    ]
    assert versions[1]["uploaded_by"] == {
        "id": stage.owner.account.id,
        "display_name": "example 的负责人",
    }
    # 账号不在库里的，只有 ID
    assert versions[0]["uploaded_by"] == {"id": "acc_test", "display_name": None}


async def test_version_detail_shows_checks_and_reviews_of_every_upload(stage: Stage) -> None:
    """重新上传过的版本号：详情是最近一次的，以前那次驳回的意见也在。"""
    reviewer = stage.reviewer.account.id
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        old = await add_version(session, package, "1.0.0", VersionStatus.REJECTED, inspected=True)
        now = utcnow()
        current = await add_version(
            session,
            package,
            "1.0.0",
            VersionStatus.IN_REVIEW,
            review_reasons=[ReviewReason.POLICY.value],
            claimed_by=reviewer,
            claimed_until=now + timedelta(minutes=5),
        )
        session.add(
            ReviewTable(
                version_id=old.id,
                reviewer_id=reviewer,
                decision=ReviewDecision.REJECT.value,
                comment="缺少说明",
            )
        )
        session.add_all(
            CheckReportTable(
                version_id=current.id,
                position=position,
                checker=checker,
                checker_version="1",
                result=CheckResult.PASSED.value,
            )
            for position, checker in ((1, "secrets"), (0, "structure"))
        )
    detail = (await stage.owner.http.get(VERSION_URL)).json()
    assert (detail["id"], detail["package"]["id"]) == (current.id, FUNCTION_ID)
    assert detail["review_reasons"] == ["policy"]
    assert [check["checker"] for check in detail["checks"]] == ["structure", "secrets"]
    (review,) = detail["reviews"]
    assert (review["version_id"], review["comment"]) == (old.id, "缺少说明")
    assert review["reviewer"]["display_name"] == "审核员"
    assert detail["claim"]["account"]["id"] == reviewer
    assert detail["manifest"]["id"] == FUNCTION_ID
    assert detail["revocation"] is None


async def test_expired_claim_is_not_shown(stage: Stage) -> None:
    async with stage.api.db() as session, session.begin():
        await add_version(
            session,
            await add_package(session, stage.publisher),
            status=VersionStatus.IN_REVIEW,
            claimed_by=stage.reviewer.account.id,
            claimed_until=utcnow() - timedelta(seconds=1),
        )
    assert (await stage.owner.http.get(VERSION_URL)).json()["claim"] is None


async def test_publisher_sees_why_a_version_was_revoked(stage: Stage) -> None:
    """吊销已经提交、元数据还没发布出去：原因看得到，时间还没有。"""
    async with stage.api.db() as session, session.begin():
        await add_version(
            session,
            await add_package(session, stage.publisher),
            pending_status=VersionStatus.REVOKED.value,
            revoked_reason="vulnerability",
            revoked_note="依赖有漏洞",
            revoked_by=stage.reviewer.account.id,
        )
    detail = (await stage.owner.http.get(VERSION_URL)).json()
    assert (detail["status"], detail["pending_status"]) == ("published", "revoked")
    assert detail["revocation"] == {
        "reason": "vulnerability",
        "note": "依赖有漏洞",
        "revoked_by": {"id": stage.reviewer.account.id, "display_name": "审核员"},
        "revoked_at": None,
    }


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("com.example/%0A", "PACKAGE_NOT_FOUND"),
        ("com.example/" + "a" * 300, "PACKAGE_NOT_FOUND"),
        (f"{FUNCTION_ID}/versions/1.0.0%0A", "VERSION_NOT_FOUND"),
        (f"{FUNCTION_ID}/versions/" + "1" * 300, "VERSION_NOT_FOUND"),
        (f"{FUNCTION_ID}/versions/9.9.9", "VERSION_NOT_FOUND"),
    ],
)
async def test_impossible_names_are_just_not_found(stage: Stage, path: str, code: str) -> None:
    """不可能存在的写法也是 404，不会因为存不进审计变成 500。"""
    async with stage.api.db() as session, session.begin():
        await add_version(session, await add_package(session, stage.publisher))
    response = await stage.reviewer.http.get(f"/packages/{path}")
    assert (response.status_code, response.json()["code"]) == (404, code)
