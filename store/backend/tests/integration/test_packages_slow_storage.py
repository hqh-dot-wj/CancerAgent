"""对象存储慢的时候（docs/design/store-v1.md 4.5、4.7）：不占着数据库连接，也不锁着别人。

连接池只有一个连接：占着它等存储的话，别的请求全都要等。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager

import httpx
import pytest
from sqlalchemy import select, update

from app.config import StoreSettings
from app.enums import NamespaceStatus, VersionStatus
from app.packages.tables import PackageVersionTable
from app.publishers.tables import NamespaceTable
from app.storage import Bucket
from tests.conftest import StoreApi, make_settings
from tests.support.locks import wait_until_blocked
from tests.support.packages import FUNCTION_ID, function_manifest, function_package
from tests.support.stage import Stage, set_stage
from tests.support.storage import MemoryStorage
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration
DEADLINE_SECONDS = 10
VERSION_URL = f"/packages/{FUNCTION_ID}/versions/1.1.0"


class HeldStorage(MemoryStorage):
    """hold 以后的第一次读写停在那里，等 release。"""

    def __init__(self) -> None:
        super().__init__()
        self.reached = asyncio.Event()
        self._opened = asyncio.Event()
        self._holds = False

    def hold(self) -> None:
        self._holds = True

    def release(self) -> None:
        self._opened.set()

    async def _pause(self) -> None:
        if self._holds:
            self._holds = False
            self.reached.set()
            await self._opened.wait()

    async def get(self, bucket: Bucket, key: str) -> bytes:
        await self._pause()
        return await super().get(bucket, key)

    async def put(self, bucket: Bucket, key: str, data: bytes, **headers: str | None) -> None:
        await self._pause()
        await super().put(bucket, key, data)


@pytest.fixture
def settings(pg_url: str) -> StoreSettings:
    return make_settings(database_url=pg_url, db_pool_size=1, db_max_overflow=0)


@pytest.fixture
def storage() -> HeldStorage:
    return HeldStorage()


@pytest.fixture
async def stage(api: StoreApi) -> Stage:
    return await set_stage(api)


@asynccontextmanager
async def _held(
    storage: HeldStorage, request: Awaitable[httpx.Response]
) -> AsyncIterator[asyncio.Task[httpx.Response]]:
    """里面的代码跑的时候，这个请求正停在读写对象存储上。"""
    storage.hold()
    async with asyncio.timeout(DEADLINE_SECONDS):
        task = asyncio.ensure_future(request)
        await storage.reached.wait()
        yield task
        storage.release()
        await task


async def _upload(stage: Stage, version: str = "1.0.0") -> httpx.Response:
    data = function_package(function_manifest(version=version))
    return await stage.owner.http.post("/packages/uploads", files={"file": ("a.agentpkg", data)})


async def _versions(stage: Stage) -> list[PackageVersionTable]:
    async with stage.api.db() as session:
        return list(await session.scalars(select(PackageVersionTable)))


@pytest.mark.parametrize(
    "path",
    ["/files", "/file?path=README.md", "/changes", "/diff?path=README.md"],
    ids=["files", "file", "changes", "diff"],
)
async def test_downloads_do_not_hold_the_connection(
    stage: Stage, storage: HeldStorage, path: str
) -> None:
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        for version in ("1.0.0", "1.1.0"):
            data = function_package(function_manifest(version=version))
            await add_version(session, package, version, artifact=(storage, data))
    async with _held(storage, stage.reviewer.http.get(VERSION_URL + path)) as slow:
        assert (await stage.owner.http.get("/me")).status_code == 200
    assert slow.result().status_code == 200, slow.result().text


async def test_publisher_disabled_while_the_artifact_is_being_stored(
    stage: Stage, storage: HeldStorage
) -> None:
    """停用不用等上传；等制品存好，上传再查一遍，也就传不上去了。"""
    async with _held(storage, _upload(stage)) as uploading:
        body = {"status": "disabled"}
        disabled = await stage.admin.http.patch("/publishers/example", json=body)
        assert disabled.status_code == 200, disabled.text
    refused = uploading.result()
    assert (refused.status_code, refused.json()["code"]) == (403, "PUBLISHER_DISABLED")
    assert await _versions(stage) == []
    assert storage.objects == {}
    (event,) = await stage.events("version.upload")
    assert (event.outcome, event.error_code) == ("denied", "PUBLISHER_DISABLED")
    assert event.target_id == f"{FUNCTION_ID}@1.0.0"


async def test_same_number_uploaded_while_the_first_is_being_stored(
    stage: Stage, storage: HeldStorage
) -> None:
    """先写进库的算数，后到的 409，它的制品也不留。"""
    async with _held(storage, _upload(stage)) as slow:
        quick = await _upload(stage)
        assert quick.status_code == 201, quick.text
    assert (slow.result().status_code, slow.result().json()["code"]) == (409, "VERSION_EXISTS")
    (row,) = await _versions(stage)
    assert row.id == quick.json()["version"]["id"]
    assert set(storage.objects) == {(Bucket.PRIVATE, row.object_key)}


async def test_no_version_appears_after_the_namespace_is_revoked(
    stage: Stage, storage: HeldStorage
) -> None:
    """命名空间正在收回：上传等它收回完，再看就不是自己的了。"""
    async with stage.api.db() as session, session.begin():
        await add_package(session, stage.publisher)
    async with asyncio.timeout(DEADLINE_SECONDS), stage.api.db() as revoking:
        async with revoking.begin():
            revoked = {"status": NamespaceStatus.REVOKED.value}
            await revoking.execute(update(NamespaceTable).values(revoked))
            uploading = asyncio.ensure_future(_upload(stage))
            await wait_until_blocked(stage.api.db)
        response = await uploading
    assert (response.status_code, response.json()["code"]) == (403, "NAMESPACE_NOT_VERIFIED")
    assert await _versions(stage) == []
    assert storage.objects == {}


async def test_waiting_reviews_are_untouched(stage: Stage, storage: HeldStorage) -> None:
    """上传新版本慢的时候，同一个包里在审的版本照样能认领。"""
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        waiting = await add_version(session, package, status=VersionStatus.IN_REVIEW)
    async with _held(storage, _upload(stage, "1.1.0")) as uploading:
        claimed = await stage.reviewer.http.post(f"/reviews/{waiting.id}/claim")
        assert claimed.status_code == 200, claimed.text
    assert uploading.result().status_code == 201, uploading.result().text
