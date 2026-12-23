"""发布中途失败、和别的操作撞在一起时，客户端看到的始终是一致的（docs/design/store-v1.md 5.4）。"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.enums import TufRole, VersionStatus
from app.ids import utcnow
from app.jobs.context import JobContext
from app.storage import Bucket, upload_key
from app.tuf.ceremony import next_root
from app.tuf.errors import MetadataCorruptError, ReleaseIncompleteError, RootUnfinishedError
from app.tuf.state import metadata_lock
from app.tuf.tables import TufMetadataTable
from tests.support.audits import audit_brief, audit_rows
from tests.support.packages import FUNCTION_ID, function_manifest, function_package
from tests.support.signing import (
    CATALOG,
    REVOCATIONS,
    Client,
    PublicServer,
    Repository,
    open_repository,
    package_versions,
    serve_public,
)
from tests.support.storage import MemoryStorage

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]
TIMESTAMP_KEY = "metadata/timestamp.json"
UPLOADS_PER_PUBLISH = 7  # 制品、README、目录、吊销清单、targets、snapshot、timestamp
# pg_locks 是整个实例的：只看自己这个库，TEST_DATABASE_URL 指着共用的实例时不碰别人的连接
COUNT_WAITING = text("""
    SELECT count(*) FROM pg_locks
    WHERE locktype = 'advisory' AND NOT granted
      AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
""")
CUT_LOCK_HOLDER = text("""
    SELECT pg_terminate_backend(pid) FROM pg_locks
    WHERE locktype = 'advisory' AND granted
      AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
""")


class FlakyStorage(MemoryStorage):
    """fail_when 按「第几次写、写哪个键」决定在哪一步出错；written 为真时先写进去再出错。

    unreadable 里的键读的时候出错。written_bodies 记下每个键写过的全部内容，用来确认带版本号的文件
    没有被换过。
    """

    def __init__(self) -> None:
        super().__init__()
        self.written_bodies: dict[str, set[bytes]] = defaultdict(set)
        self.before_put: Callable[[str], Awaitable[None]] | None = None
        self.fail_deletes = False
        self.unreadable: set[str] = set()
        self._puts = 0
        self._should_fail: Callable[[int, str], bool] = lambda _step, _key: False
        self._written = False

    def fail_when(self, should_fail: Callable[[int, str], bool], *, written: bool = False) -> None:
        self._puts = 0
        self._should_fail = should_fail
        self._written = written

    def recover(self) -> None:
        self.fail_when(lambda _step, _key: False)

    async def put(self, bucket: Bucket, key: str, data: bytes, **headers: Any) -> None:
        if self.before_put is not None:
            await self.before_put(key)
        self._puts += 1
        fails = self._should_fail(self._puts, key)
        if fails and not self._written:
            raise OSError("模拟：没写进去")
        await super().put(bucket, key, data, **headers)
        self.written_bodies[key].add(data)
        if fails:
            raise OSError("模拟：写进去了，回应丢了")

    async def get(self, bucket: Bucket, key: str) -> bytes:
        if key in self.unreadable:
            raise OSError("模拟：读不出来")
        return await super().get(bucket, key)

    async def delete(self, bucket: Bucket, key: str) -> None:
        if self.fail_deletes:
            raise OSError("模拟：删不掉")
        await super().delete(bucket, key)


@pytest.fixture
def storage() -> FlakyStorage:
    return FlakyStorage()


@pytest.fixture
def server(storage: FlakyStorage) -> Iterator[PublicServer]:
    with serve_public(storage) as running:
        yield running


@cache
def function_version(version: str) -> bytes:
    """同一个版本每次给一样的字节：zip 里记着打包的时间。"""
    return function_package(function_manifest(version=version))


def _view(client: Client) -> tuple[dict[str, str], list[str]]:
    """(版本 → 状态, 吊销的版本)。目录里列着的文件都要下载得到，状态和 targets 里的一样。"""
    statuses: dict[str, str] = {}
    for package in client.catalog():
        for item in package["versions"]:
            assert client.info(item["artifact"]).custom["status"] == item["status"]
            assert client.download(item["artifact"]) == function_version(item["version"])
            assert client.download(item["readme"]) == "# 回声\n".encode()
            statuses[item["version"]] = item["status"]
    return statuses, [item["version"] for item in client.revocations()]


@pytest.mark.parametrize("written", [False, True], ids=["not-written", "response-lost"])
async def test_failure_at_every_upload(
    job_context: JobContext,
    storage: FlakyStorage,
    server: PublicServer,
    tmp_path: Path,
    written: bool,
) -> None:
    """一次发布里同时上架、吊销，在每一次写入上各断一次。

    新来的和一直跟着的客户端都能同步，看到的要么是旧的一套，要么是新的一套；重跑以后结果正确。
    """
    repository = await open_repository(job_context)
    old_id = await repository.approve(function_version("1.0.0"))
    await repository.publish()
    await repository.request(old_id, VersionStatus.REVOKED)
    new_id = await repository.approve(function_version("1.1.0"))
    before = ({"1.0.0": "published"}, [])
    after = ({"1.1.0": "published"}, ["1.0.0"])
    follower = Client(server, repository.current_root, tmp_path).sync()

    for step in range(1, UPLOADS_PER_PUBLISH + 1):
        storage.fail_when(lambda count, _key, at=step: count == at, written=written)
        with pytest.raises(OSError, match="模拟"):
            await repository.publish()
        is_live = written and step == UPLOADS_PER_PUBLISH
        newcomer = Client(server, repository.current_root, tmp_path).sync()
        assert _view(newcomer) == (after if is_live else before), f"第 {step} 次写入"
        assert _view(follower.sync()) == _view(newcomer)
        old, new = await repository.version(old_id), await repository.version(new_id)
        assert (old.status, old.pending_status, new.status) == ("published", "revoked", "signing")

    storage.recover()
    await repository.publish()
    assert _view(follower.sync()) == after
    old, new = await repository.version(old_id), await repository.version(new_id)
    assert (old.status, old.pending_status, new.status) == ("revoked", None, "published")
    storage.written_bodies.pop(TIMESTAMP_KEY)
    replaced = [key for key, bodies in storage.written_bodies.items() if len(bodies) > 1]
    assert replaced == [], "带版本号、带哈希的文件写上去以后不能换内容"


async def test_failed_versions_are_not_reused(
    job_context: JobContext, storage: FlakyStorage
) -> None:
    repository = await open_repository(job_context)
    await repository.approve(function_version("1.0.0"))
    storage.fail_when(lambda _step, key: key == TIMESTAMP_KEY)
    for _ in range(2):
        with pytest.raises(OSError, match="模拟"):
            await repository.publish()
    storage.recover()
    await repository.publish()
    latest = await repository.versions()
    assert {latest[role] for role in (TufRole.TARGETS, TufRole.SNAPSHOT, TufRole.TIMESTAMP)} == {4}
    unused = {
        (row.role, row.version) for row in await repository.metadata_rows() if not row.published_at
    }
    assert unused == {
        (role, version) for role in ("targets", "snapshot", "timestamp") for version in (2, 3)
    }


@dataclass
class LostResponse:
    """timestamp.json 传上去了，没来得及记成上线：这一次吊销了 1.0.0，上架了 1.1.0。"""

    repository: Repository
    storage: FlakyStorage
    client: Client
    revoked_id: str
    published_id: str

    AFTER = ({"1.1.0": "published"}, ["1.0.0"])

    def seen(self) -> tuple[dict[str, str], list[str]]:
        return _view(self.client.sync())

    async def statuses(self) -> list[tuple[str, str | None]]:
        rows = [await self.repository.version(self.revoked_id)]
        rows.append(await self.repository.version(self.published_id))
        return [(row.status, row.pending_status) for row in rows]


async def _lose_response(ctx: JobContext, server: PublicServer, directory: Path) -> LostResponse:
    storage = ctx.storage
    assert isinstance(storage, FlakyStorage)
    repository = await open_repository(ctx)
    revoked_id = await repository.approve(function_version("1.0.0"))
    await repository.publish()
    await repository.request(revoked_id, VersionStatus.REVOKED)
    published_id = await repository.approve(function_version("1.1.0"))
    storage.fail_when(lambda _step, key: key == TIMESTAMP_KEY, written=True)
    with pytest.raises(OSError, match="模拟"):
        await repository.publish()
    storage.recover()
    client = Client(server, repository.current_root, directory)
    lost = LostResponse(repository, storage, client, revoked_id, published_id)
    assert lost.seen() == LostResponse.AFTER
    assert await lost.statuses() == [("published", "revoked"), ("signing", None)]
    return lost


async def test_resign_after_a_lost_response_keeps_the_revocation(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """先轮到重签：从公开桶里那一套接着签，客户端已经看到的吊销不会消失，版本的状态也补上。"""
    lost = await _lose_response(job_context, server, tmp_path)
    repository = lost.repository
    await repository.resign()
    assert lost.seen() == LostResponse.AFTER
    assert await lost.statuses() == [("revoked", None), ("published", None)]
    assert await repository.versions() == {
        TufRole.ROOT: 1,
        TufRole.TARGETS: 3,
        TufRole.SNAPSHOT: 3,
        TufRole.TIMESTAMP: 4,
    }
    (event,) = (await audit_rows(job_context.session_factory, "signing.publish"))[2:]
    assert (event.outcome, event.summary) == (
        "success",
        {
            "targets": 3,
            "snapshot": 3,
            "timestamp": 3,
            "published": [f"{FUNCTION_ID}@1.1.0"],
            "revoked": [f"{FUNCTION_ID}@1.0.0"],
            "recovered": True,
        },
    )


async def test_recovered_times_match_what_clients_already_have(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """时间按那一次发布的记：和公开的目录、吊销清单一样，接着发布也不会多出一版。"""
    lost = await _lose_response(job_context, server, tmp_path)
    repository = lost.repository
    repository.at(utcnow() + timedelta(minutes=30))
    await repository.resign()
    count = len(await repository.metadata_rows())
    await repository.publish()
    assert len(await repository.metadata_rows()) == count
    lost.client.sync()
    (entry,) = lost.client.revocations()
    revoked = await repository.version(lost.revoked_id)
    assert entry["revokedAt"] == f"{revoked.revoked_at:%Y-%m-%dT%H:%M:%SZ}"
    ((item,),) = (package["versions"] for package in lost.client.catalog())
    published = await repository.version(lost.published_id)
    assert item["publishedAt"] == f"{published.published_at:%Y-%m-%dT%H:%M:%SZ}"


@pytest.mark.parametrize("role", [TufRole.TARGETS, TufRole.TIMESTAMP])
async def test_root_publish_after_a_lost_response_keeps_the_revocation(
    job_context: JobContext, server: PublicServer, tmp_path: Path, role: TufRole
) -> None:
    """换在线密钥时重签的也是公开桶里那一套。"""
    lost = await _lose_response(job_context, server, tmp_path)
    await lost.repository.renew_root(lost.repository.rotate_key(role))
    assert lost.seen() == LostResponse.AFTER
    assert await lost.statuses() == [("revoked", None), ("published", None)]
    await lost.repository.resign()
    assert lost.seen() == LostResponse.AFTER


async def test_later_request_waits_for_the_next_publish(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """中断以后又吊销了刚上架的那个：先落到公开着的状态，吊销留给下一次发布。"""
    lost = await _lose_response(job_context, server, tmp_path)
    await lost.repository.request(lost.published_id, VersionStatus.REVOKED)
    await lost.repository.resign()
    assert await lost.statuses() == [("revoked", None), ("published", "revoked")]
    assert lost.seen() == LostResponse.AFTER
    await lost.repository.publish()
    assert await lost.statuses() == [("revoked", None), ("revoked", None)]
    assert lost.seen() == ({}, ["1.0.0", "1.1.0"])


async def test_first_publish_can_lose_its_response_too(
    job_context: JobContext, storage: FlakyStorage, server: PublicServer, tmp_path: Path
) -> None:
    repository = await open_repository(job_context, published=False)
    version_id = await repository.approve(function_version("1.0.0"))
    storage.fail_when(lambda _step, key: key == TIMESTAMP_KEY, written=True)
    with pytest.raises(OSError, match="模拟"):
        await repository.publish()
    storage.recover()
    await repository.resign()
    assert (await repository.version(version_id)).status == "published"
    assert (await repository.versions())[TufRole.TARGETS] == 1
    client = Client(server, repository.current_root, tmp_path).sync()
    assert _view(client) == ({"1.0.0": "published"}, [])


@pytest.mark.parametrize("damage", ["missing", "changed"])
async def test_recovery_without_the_revocation_list_leaves_it_to_the_next_publish(
    job_context: JobContext, server: PublicServer, tmp_path: Path, damage: str
) -> None:
    """公开桶里的吊销清单读不出来，说不准哪些已经公开：留着等发布，发布按数据库重新生成。"""
    lost = await _lose_response(job_context, server, tmp_path)
    (key,) = [
        key
        for key in lost.repository.public_keys("targets/revocations/")
        if lost.storage.objects[Bucket.PUBLIC, key].count(b"1.0.0")
    ]
    if damage == "missing":
        del lost.storage.objects[Bucket.PUBLIC, key]
    else:
        lost.storage.objects[Bucket.PUBLIC, key] = b"{}"
    await lost.repository.resign()
    assert await lost.statuses() == [("published", "revoked"), ("published", None)]
    await lost.repository.publish()
    assert await lost.statuses() == [("revoked", None), ("published", None)]
    assert lost.seen() == LostResponse.AFTER


async def test_resign_ignores_a_publish_that_never_went_online(
    job_context: JobContext, storage: FlakyStorage, server: PublicServer, tmp_path: Path
) -> None:
    """timestamp 没传上去：公开着的还是原来那一套，状态不动，等下一次发布。"""
    repository = await open_repository(job_context)
    version_id = await repository.approve(function_version("1.0.0"))
    storage.fail_when(lambda _step, key: key == TIMESTAMP_KEY)
    with pytest.raises(OSError, match="模拟"):
        await repository.publish()
    storage.recover()
    await repository.resign()
    assert (await repository.version(version_id)).status == "signing"
    client = Client(server, repository.current_root, tmp_path).sync()
    assert _view(client) == ({}, [])
    await repository.publish()
    assert _view(client.sync()) == ({"1.0.0": "published"}, [])


@pytest.mark.parametrize("damage", ["missing", "changed"])
async def test_unknown_timestamp_does_not_stop_the_resign(
    job_context: JobContext,
    storage: FlakyStorage,
    server: PublicServer,
    tmp_path: Path,
    damage: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """timestamp.json 被删了、被换了，看不出是哪一套：照记着的重签，版本号仍然往上走。"""
    lost = await _lose_response(job_context, server, tmp_path)
    if damage == "missing":
        del storage.objects[Bucket.PUBLIC, TIMESTAMP_KEY]
    else:
        storage.objects[Bucket.PUBLIC, TIMESTAMP_KEY] = b"{}"
    with caplog.at_level(logging.WARNING, logger="app.tuf.recovery"):
        await lost.repository.resign()
    assert ("对不上" in caplog.text) is (damage == "changed")
    assert await lost.statuses() == [("published", "revoked"), ("signing", None)]
    assert (await lost.repository.versions())[TufRole.TARGETS] == 4
    await lost.repository.publish()
    assert lost.seen() == LostResponse.AFTER


async def test_unfinished_root_publish_is_not_overwritten(
    job_context: JobContext, storage: FlakyStorage, server: PublicServer, tmp_path: Path
) -> None:
    """换密钥的 root publish 停在最后一步，worker 还拿着旧密钥：用旧密钥重签，客户端就不认了。"""
    repository = await open_repository(job_context)
    await repository.approve(function_version("1.0.0"))
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path).sync()
    old_signer = repository.signers.keys[TufRole.TIMESTAMP]
    draft = next_root(
        repository.current_root.signed,
        [],
        repository.rotate_key(TufRole.TIMESTAMP),
        expires=utcnow() + timedelta(days=365),
    )
    repository.offline.sign(draft)
    new_signer = repository.signers.keys[TufRole.TIMESTAMP]
    storage.fail_when(lambda _step, key: key == TIMESTAMP_KEY, written=True)
    with pytest.raises(OSError, match="模拟"):
        await repository.publish_root(draft)
    storage.recover()

    repository.signers.keys[TufRole.TIMESTAMP] = old_signer
    timestamp = storage.objects[Bucket.PUBLIC, TIMESTAMP_KEY]
    for work in (repository.resign, repository.publish):
        with pytest.raises(RootUnfinishedError, match="tuf root publish"):
            await work()
    assert storage.objects[Bucket.PUBLIC, TIMESTAMP_KEY] == timestamp
    assert _view(client.sync()) == ({"1.0.0": "published"}, [])

    repository.signers.keys[TufRole.TIMESTAMP] = new_signer
    await repository.publish_root(draft)
    await repository.resign()
    assert _view(client.sync()) == ({"1.0.0": "published"}, [])


async def test_revocation_during_a_publish_goes_to_the_next_one(
    job_context: JobContext, storage: FlakyStorage, server: PublicServer, tmp_path: Path
) -> None:
    """目标算好以后又点了吊销：这一次照常上架，吊销留给已经排上的下一个任务，不会丢。"""
    repository = await open_repository(job_context)
    version_id = await repository.approve(function_version("1.0.0"))

    async def revoke(key: str) -> None:
        if key == TIMESTAMP_KEY:
            await repository.request(version_id, VersionStatus.REVOKED)

    storage.before_put = revoke
    await repository.publish()
    storage.before_put = None
    row = await repository.version(version_id)
    assert (row.status, row.pending_status) == ("published", "revoked")
    assert row.published_at is not None

    await repository.publish()
    row = await repository.version(version_id)
    assert (row.status, row.pending_status) == ("revoked", None)
    client = Client(server, repository.current_root, tmp_path).sync()
    assert _view(client) == ({}, ["1.0.0"])


@pytest.mark.parametrize("damage", ["missing", "changed", "unreadable"])
async def test_broken_artifact_does_not_block_a_revocation(
    job_context: JobContext,
    storage: FlakyStorage,
    server: PublicServer,
    tmp_path: Path,
    damage: str,
) -> None:
    """私有桶里的制品缺了、被换成了别的、读不出来：只有这个版本不上架，任务报错，别的变动照常发布。"""
    repository = await open_repository(job_context)
    revoked_id = await repository.approve(function_version("1.0.0"))
    await repository.publish()
    await repository.request(revoked_id, VersionStatus.REVOKED)
    broken_id = await repository.approve(function_version("1.1.0"))
    await repository.approve(function_version("1.2.0"))
    key = (Bucket.PRIVATE, upload_key(broken_id))
    original = storage.objects[key]
    if damage == "missing":
        del storage.objects[key]
    elif damage == "changed":
        manifest = function_manifest(version="1.1.0")
        storage.objects[key] = function_package(manifest, {"README.md": "# 换过的\n"})
    else:
        storage.unreadable.add(upload_key(broken_id))

    with pytest.raises(ReleaseIncompleteError, match=f"{FUNCTION_ID}@1.1.0") as raised:
        await repository.publish(is_last=True)
    assert "模拟" not in str(raised.value), "底层的说明只进日志"
    client = Client(server, repository.current_root, tmp_path).sync()
    assert _view(client) == ({"1.2.0": "published"}, ["1.0.0"])
    assert (await repository.version(broken_id)).status == "signing"
    assert (await repository.version(revoked_id)).status == "revoked"
    outcomes = await audit_brief(job_context.session_factory, "signing.publish")
    assert outcomes[-2:] == [("success", None), ("failed", "SIGNING_FAILED")]

    storage.objects[key] = original
    storage.unreadable.clear()
    await repository.publish()
    assert _view(client.sync()) == ({"1.2.0": "published", "1.1.0": "published"}, ["1.0.0"])


async def _wait_for_blocked_lock(db: Factory) -> None:
    async with asyncio.timeout(10):
        while True:
            async with db() as session:
                if (await session.execute(COUNT_WAITING)).scalar_one():
                    return
            await asyncio.sleep(0.02)


async def test_metadata_changes_wait_for_the_lock(
    job_context: JobContext, storage: FlakyStorage
) -> None:
    repository = await open_repository(job_context)
    await repository.approve(function_version("1.0.0"))
    before = dict(storage.objects)
    async with metadata_lock(job_context.session_factory):
        publishing = asyncio.create_task(repository.publish())
        await _wait_for_blocked_lock(job_context.session_factory)
        assert storage.objects == before, "没拿到锁之前什么都不能写"
    await publishing
    assert (await repository.versions())[TufRole.TARGETS] == 2


async def test_two_publishes_at_once_make_one_version(job_context: JobContext) -> None:
    repository = await open_repository(job_context)
    await repository.approve(function_version("1.0.0"))
    await asyncio.gather(repository.publish(), repository.publish())
    assert (await repository.versions())[TufRole.TARGETS] == 2
    assert len(await repository.metadata_rows()) == 7, "后拿到锁的看到没有变化，不出新版本"


async def test_losing_the_lock_stops_before_the_timestamp(
    job_context: JobContext, storage: FlakyStorage
) -> None:
    """拿着锁的连接断了，别的进程可能已经在改：不能再覆盖 timestamp.json。"""
    repository = await open_repository(job_context)
    await repository.approve(function_version("1.0.0"))
    timestamp = storage.objects[Bucket.PUBLIC, TIMESTAMP_KEY]

    async def cut_connection(key: str) -> None:
        if key.endswith(".snapshot.json"):
            async with job_context.session_factory() as session:
                await session.execute(CUT_LOCK_HOLDER)

    storage.before_put = cut_connection
    with pytest.raises(DBAPIError):
        await repository.publish()
    assert storage.objects[Bucket.PUBLIC, TIMESTAMP_KEY] == timestamp
    storage.before_put = None
    await repository.publish()
    assert (await repository.versions())[TufRole.TIMESTAMP] == 3


async def test_losing_the_lock_after_the_timestamp_leaves_the_settling_to_the_next_run(
    job_context: JobContext, storage: FlakyStorage
) -> None:
    """timestamp 传上去以后锁丢了：别人可能已经接着做，这一次不再改版本的状态。"""
    repository = await open_repository(job_context)
    version_id = await repository.approve(function_version("1.0.0"))

    async def cut_connection(key: str) -> None:
        if key == TIMESTAMP_KEY:
            async with job_context.session_factory() as session:
                await session.execute(CUT_LOCK_HOLDER)

    storage.before_put = cut_connection
    with pytest.raises(DBAPIError):
        await repository.publish()
    storage.before_put = None
    assert (await repository.version(version_id)).status == "signing"
    assert (await repository.versions())[TufRole.TARGETS] == 1
    await repository.publish()
    assert (await repository.version(version_id)).status == "published"
    assert (await repository.versions())[TufRole.TARGETS] == 2, "接上传上去的那一套，不另出一版"


async def test_settling_does_not_touch_a_version_someone_else_moved(
    job_context: JobContext, storage: FlakyStorage
) -> None:
    """发布的这段时间里状态已经被改成了吊销：不能再改回已发布。"""
    repository = await open_repository(job_context)
    version_id = await repository.approve(function_version("1.0.0"))

    async def settle_first(key: str) -> None:
        if key == TIMESTAMP_KEY:
            await repository.request(
                version_id, VersionStatus.REVOKED, status="revoked", pending_status=None
            )

    storage.before_put = settle_first
    await repository.publish()
    storage.before_put = None
    row = await repository.version(version_id)
    assert (row.status, row.published_at) == ("revoked", None)


async def test_metadata_changed_in_the_database_is_refused(
    job_context: JobContext, storage: FlakyStorage
) -> None:
    """库里的 targets 被人改过，签名就对不上了：不能接着它往下签。"""
    repository = await open_repository(job_context)
    await repository.approve(function_version("1.0.0"))
    await repository.publish()
    current = (TufRole.TARGETS.value, 2)
    async with job_context.session_factory() as session, session.begin():
        row = await session.get_one(TufMetadataTable, current)
        changed = row.body.replace(b'"status":"published"', b'"status":"withdrawn"')
        assert changed != row.body
        row.body = changed
    before = dict(storage.objects)
    with pytest.raises(MetadataCorruptError, match="targets"):
        await repository.resign()
    with pytest.raises(MetadataCorruptError, match="targets"):
        await repository.publish()
    assert storage.objects == before


@pytest.mark.parametrize("next_job", ["publish", "resign"])
async def test_failed_cleanup_is_retried_by_the_next_job(
    job_context: JobContext, storage: FlakyStorage, next_job: str
) -> None:
    """不用等到又有变动要发布：每小时的重签也接着清。"""
    repository = await open_repository(job_context)
    version_id = await repository.approve(function_version("1.0.0"))
    await repository.publish()
    await repository.request(version_id, VersionStatus.REVOKED)
    storage.fail_deletes = True
    await repository.publish()
    assert (await repository.version(version_id)).status == "revoked", "删不掉不影响吊销"
    assert len(repository.public_keys("targets/packages/")) == 2

    storage.fail_deletes = False
    await getattr(repository, next_job)()
    assert repository.public_keys("targets/packages/") == []


async def test_revoked_artifact_is_archived_before_it_is_deleted(
    job_context: JobContext, storage: FlakyStorage
) -> None:
    """私有桶里那一份万一没了，删公开的之前先存回去；存不进去就先不删。"""
    repository = await open_repository(job_context)
    data = function_version("1.0.0")
    version_id = await repository.approve(data)
    await repository.publish()
    await repository.request(version_id, VersionStatus.REVOKED)
    archive = (Bucket.PRIVATE, upload_key(version_id))
    del storage.objects[archive]

    storage.fail_when(lambda _step, key: key == upload_key(version_id))
    await repository.publish()
    assert len(repository.public_keys("targets/packages/")) == 2
    storage.recover()
    await repository.publish()
    assert storage.objects[archive] == data
    assert repository.public_keys("targets/packages/") == []


@pytest.mark.parametrize("path", [CATALOG, REVOCATIONS])
@pytest.mark.parametrize("damage", ["missing", "changed"])
async def test_lost_documents_are_written_again(
    job_context: JobContext,
    storage: FlakyStorage,
    server: PublicServer,
    tmp_path: Path,
    path: str,
    damage: str,
) -> None:
    """公开桶里的目录、吊销清单丢了或者被改了，下一次发布按数据库重新生成。"""
    repository = await open_repository(job_context)
    revoked_id = await repository.approve(function_version("1.0.0"))
    await repository.approve(function_version("1.1.0"))
    await repository.publish()
    await repository.request(revoked_id, VersionStatus.REVOKED)
    await repository.publish()
    digest = (await repository.targets()).targets[path].hashes["sha256"]
    directory, _, name = path.rpartition("/")
    key = (Bucket.PUBLIC, f"targets/{directory}/{digest}.{name}")
    if damage == "missing":
        del storage.objects[key]
    else:
        storage.objects[key] = b"{}"
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path).sync()
    assert _view(client) == ({"1.1.0": "published"}, ["1.0.0"])
    assert package_versions(client.catalog()) == {FUNCTION_ID: {"1.1.0": "published"}}
