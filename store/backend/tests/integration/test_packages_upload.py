"""上传：收请求体、检查的顺序、建版本和拒绝（docs/design/store-v1.md 3.5、4.5 第 1 步）。"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from starlette.requests import ClientDisconnect

from app.api import CLIENT_HEADER
from app.audit import StoreAuditEventTable
from app.enums import ActiveStatus, MemberRole, NamespaceStatus, VersionStatus
from app.ids import utcnow
from app.jobs.queue import PRIORITY_NORMAL
from app.packages.tables import PackageTable, PackageVersionTable
from app.packages.upload_body import PACKAGE_MAX_BYTES
from app.publishers.tables import NamespaceTable, PublisherTable
from app.storage import Bucket
from tests.conftest import StoreApi
from tests.support.accounts import add_member
from tests.support.packages import (
    FUNCTION_ID,
    function_manifest,
    function_package,
    skill_manifest,
    skill_package,
    zip_bytes,
)
from tests.support.stage import Caller, Stage, set_stage
from tests.support.storage import MemoryStorage
from tests.support.versions import add_package, add_version

pytestmark = [pytest.mark.integration, pytest.mark.security]
URL = "/packages/uploads"
UPLOAD = "version.upload"
_CHUNK = b"\x00" * (256 * 1024)


@pytest.fixture
async def stage(api: StoreApi) -> Stage:
    return await set_stage(api)


async def _upload(caller: Caller, data: bytes) -> httpx.Response:
    return await caller.http.post(URL, files={"file": ("echo.agentpkg", data)})


def _package(version: str = "1.0.0", **overrides: Any) -> bytes:
    return function_package(function_manifest(version=version, **overrides))


async def _versions(stage: Stage) -> list[PackageVersionTable]:
    async with stage.api.db() as session:
        rows = await session.scalars(select(PackageVersionTable).order_by(PackageVersionTable.id))
        return list(rows)


async def _assert_refused(
    stage: Stage, storage: MemoryStorage, response: httpx.Response, status: int, code: str
) -> StoreAuditEventTable:
    """错误码对，什么都没存下来，审计里有一条被拒绝的；返回这条审计。"""
    assert (response.status_code, response.json()["code"]) == (status, code), response.text
    assert storage.objects == {}
    assert await stage.jobs() == []
    events = [event for event in await stage.events(UPLOAD) if event.outcome == "denied"]
    assert [event.error_code for event in events] == [code]
    return events[0]


async def test_upload_creates_a_version_and_queues_the_checks(
    stage: Stage, storage: MemoryStorage
) -> None:
    """成员也能传。制品原样进私有桶，检查任务和审计都有。"""
    async with stage.api.db() as session, session.begin():
        account = await add_member(session, stage.publisher, MemberRole.MEMBER)
    member = Caller(account, await stage.api.sign_in(account))
    data = _package()
    response = await _upload(member, data)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["package"] == {
        "id": FUNCTION_ID,
        "type": "function",
        "display_name": "回声",
        "publisher": {"name": "example", "display_name": "example 科技"},
    }
    assert (body["version"]["version"], body["version"]["status"]) == ("1.0.0", "checking")
    assert body["version"]["uploaded_by"]["id"] == account.id

    (row,) = await _versions(stage)
    assert (row.id, row.package_id, row.status) == (body["version"]["id"], FUNCTION_ID, "checking")
    assert (row.sha256, row.size) == (hashlib.sha256(data).hexdigest(), len(data))
    assert storage.objects == {(Bucket.PRIVATE, row.object_key): data}
    assert await stage.jobs() == [("check_version", {"version_id": row.id}, PRIORITY_NORMAL)]
    (event,) = await stage.events(UPLOAD)
    assert (event.outcome, event.actor_id) == ("success", account.id)
    assert (event.target_type, event.target_id) == ("version", f"{FUNCTION_ID}@1.0.0")
    assert event.summary == {
        "publisher_id": stage.publisher.id,
        "version_id": row.id,
        "size": len(data),
    }


async def test_package_shows_the_name_and_summary_of_the_last_upload(stage: Stage) -> None:
    assert (await _upload(stage.owner, _package("1.0.0"))).status_code == 201
    renamed = _package("1.1.0", displayName="回声二号", summary="换了说明")
    assert (await _upload(stage.owner, renamed)).status_code == 201
    (item,) = (await stage.owner.http.get("/packages")).json()["items"]
    assert (item["display_name"], item["summary"]) == ("回声二号", "换了说明")
    assert item["latest"]["version"] == "1.1.0"


async def test_broken_package_lists_every_issue(stage: Stage, storage: MemoryStorage) -> None:
    manifest = function_manifest(id="NotAnId", version="第一版")
    response = await _upload(stage.owner, function_package(manifest))
    event = await _assert_refused(stage, storage, response, 400, "PACKAGE_INVALID")
    issues = response.json()["issues"]
    assert len(issues) >= 2
    assert all(set(issue) == {"code", "path", "message"} for issue in issues)
    # 读不出是哪个包，审计里就没有目标
    assert (event.target_type, event.target_id) == ("version", None)


@pytest.mark.parametrize("data", [b"not a zip", b"", zip_bytes({"README.md": "# 没有清单\n"})])
async def test_files_that_are_not_packages(
    stage: Stage, storage: MemoryStorage, data: bytes
) -> None:
    response = await _upload(stage.owner, data)
    await _assert_refused(stage, storage, response, 400, "PACKAGE_INVALID")


async def test_other_publishers_namespace_looks_unverified(
    stage: Stage, storage: MemoryStorage
) -> None:
    """传不进别人的命名空间，而且看不出它归谁：和没人认证过的一模一样。"""
    taken = await _upload(stage.stranger, _package())
    await _assert_refused(stage, storage, taken, 403, "NAMESPACE_NOT_VERIFIED")
    free = await _upload(stage.stranger, _package(id="org.nobody/echo-tool"))
    varying = ("request_id",)
    bodies = [
        {key: value for key, value in response.json().items() if key not in varying}
        for response in (taken, free)
    ]
    assert bodies[0] == bodies[1]
    assert await _versions(stage) == []


@pytest.mark.parametrize("status", [NamespaceStatus.PENDING, NamespaceStatus.REVOKED])
async def test_namespace_must_be_verified(
    stage: Stage, storage: MemoryStorage, status: NamespaceStatus
) -> None:
    async with stage.api.db() as session, session.begin():
        await session.execute(update(NamespaceTable).values(status=status.value))
    response = await _upload(stage.owner, _package())
    await _assert_refused(stage, storage, response, 403, "NAMESPACE_NOT_VERIFIED")


async def test_staff_cannot_upload(stage: Stage, storage: MemoryStorage) -> None:
    response = await _upload(stage.reviewer, _package())
    await _assert_refused(stage, storage, response, 403, "PERMISSION_DENIED")


async def test_disabled_publisher_cannot_upload(stage: Stage, storage: MemoryStorage) -> None:
    async with stage.api.db() as session, session.begin():
        await session.execute(update(PublisherTable).values(status=ActiveStatus.DISABLED.value))
    response = await _upload(stage.owner, _package())
    await _assert_refused(stage, storage, response, 403, "PUBLISHER_DISABLED")


async def test_package_type_never_changes(stage: Stage, storage: MemoryStorage) -> None:
    async with stage.api.db() as session, session.begin():
        await add_package(session, stage.publisher)
    response = await _upload(stage.owner, skill_package(skill_manifest(id=FUNCTION_ID)))
    event = await _assert_refused(stage, storage, response, 409, "PACKAGE_TYPE_MISMATCH")
    assert event.target_id == f"{FUNCTION_ID}@1.0.0"


async def test_package_stays_with_its_publisher_when_the_namespace_moves(
    stage: Stage, storage: MemoryStorage
) -> None:
    """命名空间收回后给了别人：新主人传不了旧主人已有的包，类型对不对都一样。"""
    async with stage.api.db() as session, session.begin():
        await add_package(session, stage.publisher)
        await session.execute(
            update(NamespaceTable)
            .where(NamespaceTable.name == "com.example")
            .values(publisher_id=stage.other.id)
        )
    response = await _upload(stage.stranger, _package())
    await _assert_refused(stage, storage, response, 409, "PACKAGE_OWNED_BY_OTHER")


@pytest.mark.parametrize("status", [item for item in VersionStatus if item != "rejected"])
async def test_version_number_is_used_up_unless_rejected(
    stage: Stage, storage: MemoryStorage, status: VersionStatus
) -> None:
    async with stage.api.db() as session, session.begin():
        await add_version(session, await add_package(session, stage.publisher), status=status)
    response = await _upload(stage.owner, _package())
    await _assert_refused(stage, storage, response, 409, "VERSION_EXISTS")


async def test_rejected_number_can_be_uploaded_again(stage: Stage) -> None:
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        old = await add_version(session, package, status=VersionStatus.REJECTED)
    response = await _upload(stage.owner, _package())
    assert response.status_code == 201, response.text
    new_id = response.json()["version"]["id"]
    assert {row.id for row in await _versions(stage)} == {old.id, new_id}
    detail = (await stage.owner.http.get(f"/packages/{FUNCTION_ID}/versions/1.0.0")).json()
    assert (detail["id"], detail["status"]) == (new_id, "checking")


async def test_unfinished_versions_are_limited(stage: Stage, storage: MemoryStorage) -> None:
    """检查中、待审核、签名中的才算；别的包的不算。"""
    unfinished = (VersionStatus.CHECKING, VersionStatus.IN_REVIEW, VersionStatus.SIGNING)
    assert stage.api.settings.versions_in_progress_max == len(unfinished)
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        for minor, status in enumerate(VersionStatus):
            await add_version(session, package, f"0.{minor}.0", status)
    response = await _upload(stage.owner, _package())
    await _assert_refused(stage, storage, response, 409, "VERSIONS_IN_PROGRESS")
    neighbour = await _upload(stage.owner, _package(id="com.example/clock"))
    assert neighbour.status_code == 201

    async with stage.api.db() as session, session.begin():
        await session.execute(
            update(PackageVersionTable)
            .where(PackageVersionTable.status == VersionStatus.CHECKING.value)
            .values(status=VersionStatus.REJECTED.value)
        )
    assert (await _upload(stage.owner, _package())).status_code == 201


async def test_rate_limit_only_counts_this_publishers_recent_successes(
    stage: Stage, storage: MemoryStorage
) -> None:
    now = utcnow()
    per_hour = stage.api.settings.upload_per_hour

    def event(publisher_id: str, outcome: str, minutes: int) -> StoreAuditEventTable:
        return StoreAuditEventTable(
            at=now - timedelta(minutes=minutes),
            action=UPLOAD,
            target_type="version",
            outcome=outcome,
            summary={"publisher_id": publisher_id},
        )

    async with stage.api.db() as session, session.begin():
        session.add_all(event(stage.publisher.id, "success", 59) for _ in range(per_hour - 1))
        session.add_all(event(stage.publisher.id, "success", 61) for _ in range(5))
        session.add_all(event(stage.publisher.id, "failed", 1) for _ in range(5))
        session.add_all(event(stage.other.id, "success", 1) for _ in range(5))
    assert (await _upload(stage.owner, _package())).status_code == 201
    storage.objects.clear()
    # 限流先于包的内容：坏的包也只回 429
    limited = await _upload(stage.owner, b"not a zip")
    assert (limited.status_code, limited.json()["code"]) == (429, "UPLOAD_RATE_LIMITED")
    assert storage.objects == {}
    assert len(await _versions(stage)) == 1


class _Body:
    """边传边生成的请求体；sent 是服务端已经取走的字节数。"""

    def __init__(self, size: int) -> None:
        self.size = size
        self.sent = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        head = (
            b'--x\r\nContent-Disposition: form-data; name="file"; filename="big.agentpkg"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\n"
        )
        for part in (head, *[_CHUNK] * (self.size // len(_CHUNK)), b"\r\n--x--\r\n"):
            self.sent += len(part)
            yield part


async def _stream(client: httpx.AsyncClient, body: _Body) -> httpx.Response:
    headers = {"Content-Type": "multipart/form-data; boundary=x"}
    return await client.post(URL, content=body, headers=headers)


async def test_reading_stops_soon_after_the_size_limit(
    stage: Stage, storage: MemoryStorage
) -> None:
    body = _Body(8 * PACKAGE_MAX_BYTES)
    response = await _stream(stage.owner.http, body)
    event = await _assert_refused(stage, storage, response, 413, "PACKAGE_TOO_LARGE")
    assert body.sent < PACKAGE_MAX_BYTES + 2 * len(_CHUNK)
    assert event.actor_id == stage.owner.account.id


async def test_size_limit_is_exact(stage: Stage, storage: MemoryStorage) -> None:
    """正好 8 MiB 的过得了大小这一关，多一个字节就过不了。"""
    exact = await _upload(stage.owner, b"\x00" * PACKAGE_MAX_BYTES)
    assert (exact.status_code, exact.json()["code"]) == (400, "PACKAGE_INVALID")
    over = await _upload(stage.owner, b"\x00" * (PACKAGE_MAX_BYTES + 1))
    assert (over.status_code, over.json()["code"]) == (413, "PACKAGE_TOO_LARGE")
    assert storage.objects == {}


async def test_nothing_is_read_before_sign_in(stage: Stage) -> None:
    body = _Body(PACKAGE_MAX_BYTES)
    response = await _stream(stage.api.anonymous(), body)
    assert (response.status_code, response.json()["code"]) == (401, "UNAUTHENTICATED")
    assert body.sent == 0


async def test_nothing_is_read_from_those_who_cannot_upload(
    stage: Stage, storage: MemoryStorage
) -> None:
    async with stage.api.db() as session, session.begin():
        disabled = {"status": ActiveStatus.DISABLED.value}
        await session.execute(update(PublisherTable).values(disabled))
    for caller, code in (
        (stage.reviewer, "PERMISSION_DENIED"),
        (stage.owner, "PUBLISHER_DISABLED"),
    ):
        body = _Body(PACKAGE_MAX_BYTES)
        response = await _stream(caller.http, body)
        assert (response.status_code, response.json()["code"]) == (403, code)
        assert body.sent == 0
        *_, event = await stage.events(UPLOAD)
        assert (event.actor_id, event.error_code) == (caller.account.id, code)
    assert storage.objects == {}


@pytest.mark.parametrize(
    "form",
    [
        {"files": [("file", ("a", b"1")), ("file", ("b", b"2"))]},
        {"files": {"package": ("a", b"1")}},
        {"files": {"file": ("a", b"1")}, "data": {"note": "x"}},
        {"data": {"file": "只是文字"}},
        {"json": {"file": "x"}},
        {},
    ],
    ids=["two-files", "wrong-field", "extra-field", "no-file", "json", "empty"],
)
async def test_only_a_single_file_is_accepted(
    stage: Stage, storage: MemoryStorage, form: dict[str, Any]
) -> None:
    response = await stage.owner.http.post(URL, **form)
    await _assert_refused(stage, storage, response, 422, "VALIDATION_ERROR")
    assert await _versions(stage) == []


async def test_dropped_connection_is_not_recorded_as_refused(
    stage: Stage, storage: MemoryStorage
) -> None:
    """传到一半断线：什么都没存下来，也不记成被拒绝。"""

    async def dropped() -> AsyncIterator[bytes]:
        yield b'--x\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\n'
        raise ClientDisconnect

    headers = {"Content-Type": "multipart/form-data; boundary=x"}
    await stage.owner.http.post(URL, content=dropped(), headers=headers)
    assert storage.objects == {}
    assert await _versions(stage) == []
    assert await stage.events(UPLOAD) == []


async def test_client_header_is_required_here_too(stage: Stage) -> None:
    del stage.owner.http.headers[CLIENT_HEADER]
    response = await _upload(stage.owner, _package())
    assert (response.status_code, response.json()["code"]) == (403, "CLIENT_HEADER_REQUIRED")
    async with stage.api.db() as session:
        assert (await session.scalars(select(PackageTable))).all() == []
