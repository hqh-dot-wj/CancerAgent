"""上传撞在一起，或者存到一半失败（docs/design/store-v1.md 4.5 第 1 步）。

规则都守得住，也不留半截东西。
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

import httpx
import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.enums import ActiveStatus, VersionStatus
from app.packages import uploads
from app.packages.tables import PackageTable, PackageVersionTable
from app.publishers.tables import PublisherTable
from app.storage import Bucket
from tests.conftest import StoreApi
from tests.support.packages import FUNCTION_ID, function_manifest, function_package
from tests.support.stage import Caller, Stage, set_stage
from tests.support.storage import MemoryStorage
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration


@pytest.fixture
async def stage(api: StoreApi) -> Stage:
    return await set_stage(api)


async def _upload(caller: Caller, version: str = "1.0.0") -> httpx.Response:
    data = function_package(function_manifest(version=version))
    return await caller.http.post("/packages/uploads", files={"file": ("a.agentpkg", data)})


def _outcomes(responses: Sequence[httpx.Response]) -> Counter[str]:
    """成功的记成 created，失败的记错误码。"""
    return Counter(
        "created" if response.status_code == 201 else response.json()["code"]
        for response in responses
    )


async def _versions(stage: Stage) -> list[PackageVersionTable]:
    async with stage.api.db() as session:
        return list(await session.scalars(select(PackageVersionTable)))


async def _assert_stored(stage: Stage, storage: MemoryStorage, count: int) -> None:
    """版本、制品、检查任务一一对应，没有多出来的。"""
    versions = await _versions(stage)
    assert len(versions) == count
    assert set(storage.objects) == {(Bucket.PRIVATE, row.object_key) for row in versions}
    queued = {payload["version_id"] for _, payload, _ in await stage.jobs()}
    assert queued == {row.id for row in versions}


@pytest.mark.parametrize("known", [False, True], ids=["first-upload", "known-package"])
async def test_same_number_uploaded_together_is_kept_once(
    stage: Stage, storage: MemoryStorage, known: bool
) -> None:
    if known:
        async with stage.api.db() as session, session.begin():
            await add_package(session, stage.publisher)
    responses = await asyncio.gather(*[_upload(stage.owner) for _ in range(4)])
    assert _outcomes(responses) == {"created": 1, "VERSION_EXISTS": 3}
    await _assert_stored(stage, storage, 1)


@pytest.mark.parametrize("known", [False, True], ids=["first-upload", "known-package"])
async def test_unfinished_limit_holds_when_uploads_race(
    stage: Stage, storage: MemoryStorage, known: bool
) -> None:
    if known:
        async with stage.api.db() as session, session.begin():
            await add_package(session, stage.publisher)
    limit = stage.api.settings.versions_in_progress_max
    responses = await asyncio.gather(
        *[_upload(stage.owner, f"1.{minor}.0") for minor in range(limit + 3)]
    )
    assert _outcomes(responses) == {"created": limit, "VERSIONS_IN_PROGRESS": 3}
    await _assert_stored(stage, storage, limit)


async def test_unique_index_catches_what_the_lock_misses(
    stage: Stage, storage: MemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """就算前面的检查漏了，重复的版本号也是 409，不是 500。"""

    async def overlook(*_: object) -> None:
        return None

    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        await add_version(session, package, status=VersionStatus.IN_REVIEW)
    monkeypatch.setattr(uploads, "_check_slot", overlook)
    assert _outcomes([await _upload(stage.owner)]) == {"VERSION_EXISTS": 1}
    assert storage.objects == {}
    assert await stage.jobs() == []


async def test_package_created_by_someone_else_meanwhile_is_a_conflict(
    stage: Stage, storage: MemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """查的时候还没有这个包，插入的时候已经有了：命名空间刚好换了主人才会这样。"""

    async def not_there_yet(*_: object) -> None:
        return None

    async with stage.api.db() as session, session.begin():
        await add_package(session, stage.other)
    monkeypatch.setattr(uploads, "_lock_package", not_there_yet)
    assert _outcomes([await _upload(stage.owner)]) == {"PACKAGE_OWNED_BY_OTHER": 1}
    assert storage.objects == {}


async def test_nothing_is_saved_when_the_artifact_cannot_be_stored(
    stage: Stage, storage: MemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object, **__: object) -> None:
        raise OSError("模拟写入失败")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "put", broken)
        with pytest.raises(OSError, match="模拟写入失败"):
            await _upload(stage.owner)
    await _assert_stored(stage, storage, 0)
    async with stage.api.db() as session:
        assert (await session.scalars(select(PackageTable))).all() == []
    assert await stage.events("version.upload") == []
    # 好了以后，同一个版本号照样能传
    assert (await _upload(stage.owner)).status_code == 201


@contextmanager
def _breaking(moment: str, storage: MemoryStorage) -> Iterator[list[int]]:
    """写版本的那个事务，提交前（before_commit）或者提交后（after_commit）断线。

    给出的列表里记着断线时存了几个制品。
    """
    stored: list[int] = []

    def fail(session: Session) -> None:
        if any(isinstance(row, PackageVersionTable) for row in session.identity_map.values()):
            stored.append(len(storage.objects))
            raise OperationalError("COMMIT", {}, Exception("模拟断线"))

    event.listen(Session, moment, fail)
    try:
        yield stored
    finally:
        event.remove(Session, moment, fail)


async def test_artifact_is_removed_when_the_commit_fails(
    stage: Stage, storage: MemoryStorage
) -> None:
    with _breaking("before_commit", storage) as stored, pytest.raises(OperationalError):
        await _upload(stage.owner)
    assert stored == [1]  # 提交之前制品已经存好了
    await _assert_stored(stage, storage, 0)


async def test_artifact_stays_when_only_the_answer_to_the_commit_is_lost(
    stage: Stage, storage: MemoryStorage
) -> None:
    """提交其实成功了，断线只丢了回应：版本已经在那里，不能把它的制品删掉。"""
    with _breaking("after_commit", storage) as stored, pytest.raises(OperationalError):
        await _upload(stage.owner)
    assert stored == [1]
    await _assert_stored(stage, storage, 1)


async def test_no_version_slips_past_a_publisher_being_revoked(
    stage: Stage, storage: MemoryStorage
) -> None:
    """上传和吊销发布者同时来：要么传不上去，要么传上去的那个也被驳回。"""
    body = {"reason": "other", "note": "测试"}
    for minor in range(6):
        async with stage.api.db() as session, session.begin():
            publisher = await session.get_one(PublisherTable, stage.publisher.id)
            publisher.status = ActiveStatus.ACTIVE.value
        uploaded, revoked = await asyncio.gather(
            _upload(stage.owner, f"1.{minor}.0"),
            stage.admin.http.post("/publishers/example/revoke", json=body),
        )
        assert revoked.status_code == 202, revoked.text
        assert set(_outcomes([uploaded])) <= {"created", "PUBLISHER_DISABLED"}
        assert {row.status for row in await _versions(stage)} <= {"rejected"}
    assert (await stage.owner.http.get(f"/packages/{FUNCTION_ID}")).status_code in (200, 404)
