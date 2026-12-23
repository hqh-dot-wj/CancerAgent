"""root 的发布、续期和换密钥（docs/design/store-v1.md 5.5）。

关心两件事：拿着旧 root 的客户端能不能接着同步；签名不够、版本不对的 root 会不会漏出去。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from securesystemslib.signer import CryptoSigner
from sqlalchemy import select
from tuf.api.exceptions import RepositoryError
from tuf.api.metadata import Metadata, Root

from app.enums import JobKind, JobStatus, TufRole
from app.ids import utcnow
from app.jobs.context import JobContext
from app.jobs.tables import JobTable
from app.storage import Bucket
from app.tuf.ceremony import next_root
from app.tuf.errors import RootRejectedError
from tests.support.audits import audit_rows
from tests.support.fakes import MemorySigners
from tests.support.packages import FUNCTION_ID, function_package
from tests.support.signing import (
    Client,
    OfflineKeys,
    PublicServer,
    Repository,
    first_root,
    open_repository,
    package_versions,
    serve_public,
)
from tests.support.storage import MemoryStorage

pytestmark = pytest.mark.integration

ONE_YEAR = timedelta(days=365)
TIMESTAMP_KEY = "metadata/timestamp.json"
ONLINE = (TufRole.TARGETS, TufRole.SNAPSHOT, TufRole.TIMESTAMP)


@pytest.fixture
def server(storage: MemoryStorage) -> Iterator[PublicServer]:
    with serve_public(storage) as running:
        yield running


async def _sees_the_package(client: Client) -> bool:
    return package_versions(client.sync().catalog()) == {FUNCTION_ID: {"1.0.0": "published"}}


async def _with_package(ctx: JobContext) -> Repository:
    repository = await open_repository(ctx)
    await repository.approve(function_package())
    await repository.publish()
    return repository


async def test_renewed_root_reaches_old_clients(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """续期两次：内容没变，在线角色不用重签；从第 1 版起步的客户端一路走到第 3 版。"""
    repository = await _with_package(job_context)
    first = repository.current_root
    client = Client(server, first, tmp_path).sync()
    timestamp = repository.storage.objects[Bucket.PUBLIC, TIMESTAMP_KEY]
    for version in (2, 3):
        result = await repository.renew_root()
        assert (result.version, result.resigned, result.is_new) == (version, (), True)
    assert repository.storage.objects[Bucket.PUBLIC, TIMESTAMP_KEY] == timestamp
    assert await _sees_the_package(client)
    assert await _sees_the_package(Client(server, first, tmp_path))
    assert repository.public_keys("metadata/")[:3] == [
        "metadata/1.root.json",
        "metadata/1.snapshot.json",
        "metadata/1.targets.json",
    ]


@pytest.mark.parametrize("role", ONLINE)
async def test_rotating_an_online_key(
    job_context: JobContext, server: PublicServer, tmp_path: Path, role: TufRole
) -> None:
    """换一把在线密钥：它和它后面的角色马上重签；拿着旧 root 的客户端接着能同步，旧密钥不再管用。"""
    repository = await _with_package(job_context)
    first = repository.current_root
    old_key = repository.signers.keys[role].public_key.keyid
    client = Client(server, first, tmp_path).sync()
    result = await repository.renew_root(repository.rotate_key(role))
    assert result.resigned == ONLINE[ONLINE.index(role) :]
    assert old_key not in repository.current_root.signed.keys
    assert await _sees_the_package(client)
    assert await _sees_the_package(Client(server, first, tmp_path))
    assert await _sees_the_package(Client(server, repository.current_root, tmp_path))

    await repository.resign()  # 后面的重签接着用新的密钥
    assert await _sees_the_package(client)


async def test_replacing_the_offline_keys(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """换一把离线密钥：要旧的一套和新的一套各有两把签名。"""
    repository = await _with_package(job_context)
    client = Client(server, repository.current_root, tmp_path).sync()
    old = repository.offline
    new = OfflineKeys()
    new.signers[:2] = old.signers[1:]
    draft = next_root(repository.current_root.signed, new.public(), {}, expires=utcnow() + ONE_YEAR)
    draft.sign(new.signers[2], append=True)
    draft.sign(old.signers[1], append=True)
    with pytest.raises(RootRejectedError, match="现在的 root 要求的签名还差 1 个"):
        await repository.publish_root(draft)
    draft.sign(old.signers[2], append=True)
    await repository.publish_root(draft)
    repository.offline = new
    assert await _sees_the_package(client)
    await repository.renew_root()
    assert await _sees_the_package(client)


def _unsigned(repository: Repository) -> Metadata[Root]:
    return next_root(repository.current_root.signed, [], {}, expires=utcnow() + ONE_YEAR)


def _one_signature(repository: Repository) -> Metadata[Root]:
    return repository.offline.sign(_unsigned(repository), count=1)


def _same_key_twice(repository: Repository) -> Metadata[Root]:
    return repository.offline.sign(_one_signature(repository), count=1)


def _skipped_version(repository: Repository) -> Metadata[Root]:
    draft = _unsigned(repository)
    draft.signed.version += 1
    return repository.offline.sign(draft)


def _repeated_version(repository: Repository) -> Metadata[Root]:
    draft = _unsigned(repository)
    draft.signed.version -= 1
    draft.signed.expires -= timedelta(days=1)  # 一模一样的那份算早就发布过了
    return repository.offline.sign(draft)


def _expired(repository: Repository) -> Metadata[Root]:
    draft = _unsigned(repository)
    draft.signed.expires = utcnow() - timedelta(seconds=1)
    return repository.offline.sign(draft)


def _strangers(repository: Repository) -> Metadata[Root]:
    strangers = OfflineKeys()
    draft = next_root(
        repository.current_root.signed, strangers.public(), {}, expires=utcnow() + ONE_YEAR
    )
    return strangers.sign(draft)


@pytest.mark.security
@pytest.mark.parametrize(
    ("make_draft", "reason"),
    [
        (_unsigned, "还差 2 个"),
        (_one_signature, "还差 1 个"),
        (_same_key_twice, "还差 1 个"),
        (_skipped_version, "版本号要是 2，这一份是 3"),
        (_repeated_version, "版本号要是 2，这一份是 1"),
        (_expired, "已经过期"),
        (_strangers, "现在的 root 要求的签名还差 2 个"),
    ],
)
async def test_bad_root_is_not_published(
    job_context: JobContext, make_draft: Callable[[Repository], Metadata[Root]], reason: str
) -> None:
    repository = await open_repository(job_context)
    before = dict(repository.storage.objects)
    with pytest.raises(RootRejectedError, match=reason):
        await repository.publish_root(make_draft(repository))
    assert repository.storage.objects == before
    assert (await repository.versions())[TufRole.ROOT] == 1


async def test_first_root_needs_two_signatures(
    job_context: JobContext, storage: MemoryStorage
) -> None:
    signers = MemorySigners()
    repository = Repository(replace(job_context, signers=signers), storage, signers)
    draft = first_root(repository.offline, signers.public_keys())
    draft.signatures.popitem()
    with pytest.raises(RootRejectedError, match="自己要求的签名还差 1 个"):
        await repository.publish_root(draft)
    assert (storage.objects, await repository.metadata_rows()) == ({}, [])


@pytest.mark.security
@pytest.mark.parametrize("role", ONLINE)
@pytest.mark.parametrize("is_first", [True, False], ids=["first", "rotation"])
async def test_signers_must_match_the_new_root(
    job_context: JobContext, storage: MemoryStorage, role: TufRole, is_first: bool
) -> None:
    """worker 还没换上新的签名器就发布：在上传之前报错，不会让客户端信任一把签不出来的密钥。"""
    signers = MemorySigners()
    repository = Repository(replace(job_context, signers=signers), storage, signers)
    if not is_first:
        await repository.publish_root(first_root(repository.offline, signers.public_keys()))
        await repository.publish()
    before = dict(storage.objects)
    unknown = {role: CryptoSigner.generate_ecdsa().public_key}
    with pytest.raises(ValueError, match="对不上"):
        if is_first:
            draft = first_root(repository.offline, signers.public_keys() | unknown)
            await repository.publish_root(draft)
        else:
            await repository.renew_root(unknown)
    assert storage.objects == before


@pytest.mark.security
async def test_second_root_with_the_same_version_is_refused(job_context: JobContext) -> None:
    """公开桶里已经有第 2 版 root 的另一份（如数据库从备份恢复过）：客户端可能信任了它，不能换。"""
    repository = await open_repository(job_context)
    other = repository.offline.sign(_unsigned(repository))
    key = (Bucket.PUBLIC, "metadata/2.root.json")
    repository.storage.objects[key] = other.to_bytes()
    with pytest.raises(RootRejectedError, match="已经有另一份版本 2"):
        await repository.renew_root(expires=utcnow() + timedelta(days=30))
    assert repository.storage.objects[key] == other.to_bytes()
    await repository.publish_root(other)
    assert (await repository.versions())[TufRole.ROOT] == 2


async def test_interrupted_rotation_can_be_run_again(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """root 传上去了，timestamp 没传成：这时客户端同步不了；用同一份 root 再跑一次就好了。"""
    repository = await _with_package(job_context)
    client = Client(server, repository.current_root, tmp_path).sync()
    draft = next_root(
        repository.current_root.signed,
        [],
        repository.rotate_key(TufRole.TIMESTAMP),
        expires=utcnow() + ONE_YEAR,
    )
    repository.offline.sign(draft)
    repository.storage.fail_puts.add(TIMESTAMP_KEY)
    with pytest.raises(OSError, match="模拟"):
        await repository.publish_root(draft)
    with pytest.raises(RepositoryError):
        client.sync()

    repository.storage.fail_puts.clear()
    result = await repository.publish_root(draft)
    assert (result.is_new, result.resigned) == (True, (TufRole.TIMESTAMP,))
    assert await _sees_the_package(client)
    again = await repository.publish_root(draft)
    assert (again.version, again.is_new) == (2, False)


async def test_root_is_audited_and_schedules_a_publish(job_context: JobContext) -> None:
    repository = await open_repository(job_context, published=False)
    await repository.publish()
    await repository.renew_root(repository.rotate_key(TufRole.SNAPSHOT))
    events = await audit_rows(job_context.session_factory, "signing.root")
    assert [(event.actor_id, event.target_type, event.target_id) for event in events] == [
        ("system", "tuf", "root")
    ] * 2
    assert events[1].summary == {
        "version": 2,
        "expires_at": repository.current_root.signed.expires.isoformat(),
        "resigned": ["snapshot", "timestamp"],
    }
    async with job_context.session_factory() as session:
        jobs = list(await session.scalars(select(JobTable)))
    assert [(job.kind, job.status) for job in jobs] == [
        (JobKind.PUBLISH_CHANGES.value, JobStatus.QUEUED.value)
    ], "两次发布 root 排的任务合并成一个"
