"""到期前重签，和旧文件的保留（docs/design/store-v1.md 5.1、5.2、5.4）。

时钟往前拨着跑任务，最后一步停在现在：ngclient 按真的时间判断过没过期。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select, update

from app.enums import JobKind, TufRole, VersionStatus
from app.ids import utcnow
from app.jobs.context import JobContext
from app.jobs.tables import JobTable
from app.storage import Bucket
from tests.support.audits import audit_rows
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

ALMOST = timedelta(seconds=5)


@pytest.fixture
def server(storage: MemoryStorage) -> Iterator[PublicServer]:
    with serve_public(storage) as running:
        yield running


async def _queued_kinds(ctx: JobContext) -> list[str]:
    async with ctx.session_factory() as session:
        return list(await session.scalars(select(JobTable.kind)))


async def _clear_queue(ctx: JobContext) -> None:
    """发布 root 时排的任务，测试里已经直接跑过了。"""
    async with ctx.session_factory() as session, session.begin():
        await session.execute(delete(JobTable))


@pytest.mark.parametrize(
    ("age", "renewed"),
    [
        (timedelta(hours=1), {TufRole.TIMESTAMP}),
        (timedelta(days=5) - ALMOST, {TufRole.TIMESTAMP}),
        (timedelta(days=5) + ALMOST, {TufRole.TIMESTAMP, TufRole.SNAPSHOT}),
        (timedelta(days=23) - ALMOST, {TufRole.TIMESTAMP, TufRole.SNAPSHOT}),
        (timedelta(days=23) + ALMOST, {TufRole.TIMESTAMP, TufRole.SNAPSHOT, TufRole.TARGETS}),
    ],
    ids=["1h", "just-under-5d", "over-5d", "just-under-23d", "over-23d"],
)
async def test_roles_are_renewed_when_they_come_due(
    job_context: JobContext,
    server: PublicServer,
    tmp_path: Path,
    age: timedelta,
    renewed: set[TufRole],
) -> None:
    """timestamp 每次都签；snapshot（7 天有效）剩 2 天、targets（30 天有效）剩 7 天时一起签。"""
    now = utcnow()
    repository = await open_repository(job_context, published=False)
    repository.at(now - age)
    await repository.approve(function_package())
    await repository.publish()
    before = (await repository.targets()).targets

    repository.at(now)
    await repository.resign()
    versions = await repository.versions()
    assert {role for role, version in versions.items() if version == 2} == renewed
    assert (await repository.targets()).targets == before, "内容一点没变"
    client = Client(server, repository.current_root, tmp_path).sync()
    assert package_versions(client.catalog()) == {FUNCTION_ID: {"1.0.0": "published"}}
    (event,) = await audit_rows(job_context.session_factory, "signing.resign")
    assert event.actor_id == "system"
    assert event.summary == {role.value: 2 for role in renewed}


async def test_resign_leaves_changes_to_the_publish_job(job_context: JobContext) -> None:
    """重签不管数据库里有没有新的变动；有的话把发布任务排上，之前重试到上限停了的也能接着做。"""
    repository = await open_repository(job_context)
    await _clear_queue(job_context)
    await repository.resign()
    assert await _queued_kinds(job_context) == []

    version_id = await repository.approve(function_package())
    await repository.resign()
    assert (await repository.version(version_id)).status == "signing"
    assert (await repository.versions())[TufRole.TARGETS] == 1
    assert await _queued_kinds(job_context) == [JobKind.PUBLISH_CHANGES.value]


async def test_resign_does_not_renew_the_retries_of_a_failing_publish(
    job_context: JobContext,
) -> None:
    """重签不是新的变动。每小时都让它从头数的话，一直失败的发布永远到不了最后一次，也就没有审计。"""
    repository = await open_repository(job_context)
    await _clear_queue(job_context)
    await repository.approve(function_package())
    await repository.resign()
    async with job_context.session_factory() as session, session.begin():
        await session.execute(update(JobTable).values(attempts=7))
    await repository.resign()
    async with job_context.session_factory() as session:
        (job,) = await session.scalars(select(JobTable))
    assert (job.attempts, job.retry_from) == (7, 0)


async def test_resign_before_the_first_publish_only_schedules_it(job_context: JobContext) -> None:
    repository = await open_repository(job_context, published=False)
    await _clear_queue(job_context)
    await repository.resign()
    assert await repository.versions() == {TufRole.ROOT: 1}
    assert await _queued_kinds(job_context) == [JobKind.PUBLISH_CHANGES.value]


async def test_root_close_to_expiry_is_reported(
    job_context: JobContext, caplog: pytest.LogCaptureFixture
) -> None:
    repository = await open_repository(job_context)
    now = utcnow()
    await repository.renew_root(expires=now + timedelta(days=61))
    with caplog.at_level(logging.WARNING, logger="app.tuf.resigning"):
        await repository.resign()
        assert "要开仪式续期" not in caplog.text
        repository.at(now + timedelta(days=1, minutes=1))
        await repository.resign()
    assert "要开仪式续期" in caplog.text


def _document_keys(repository: Repository) -> list[str]:
    return repository.public_keys("targets/catalog/") + repository.public_keys(
        "targets/revocations/"
    )


async def test_replaced_files_are_kept_for_seven_days(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """旧的元数据和目录在被替换 7 天以后才删，正在同步的客户端来得及读完；root 一直留着。"""
    now = utcnow()
    replaced = now - timedelta(days=7) - timedelta(minutes=1)
    repository = await open_repository(job_context, published=False)
    repository.at(replaced - timedelta(days=1))
    await repository.publish()  # 第 1 版：空的目录
    first = (await repository.targets()).targets
    repository.at(replaced)
    await repository.approve(function_package())
    await repository.publish()  # 第 2 版：目录变了，吊销清单没变
    second = (await repository.targets()).targets
    others = ["metadata/notes.txt", "targets/other/1.0.0/file"]
    for key in others:
        repository.storage.objects[Bucket.PUBLIC, key] = b"not mine"

    repository.at(replaced + timedelta(days=7) - ALMOST)
    await repository.resign()
    assert "metadata/1.targets.json" in repository.public_keys(), "还不到 7 天"

    repository.at(now)
    await repository.resign()
    assert repository.public_keys("metadata/") == [
        "metadata/1.root.json",
        "metadata/2.snapshot.json",
        "metadata/2.targets.json",
        "metadata/3.snapshot.json",
        "metadata/notes.txt",
        "metadata/timestamp.json",
    ]
    catalog, revocations = (second[path].hashes["sha256"] for path in (CATALOG, REVOCATIONS))
    assert first[CATALOG].hashes["sha256"] != catalog
    assert _document_keys(repository) == [
        f"targets/catalog/v1/{catalog}.index.json",
        f"targets/revocations/v1/{revocations}.index.json",
    ]
    assert set(others) <= set(repository.public_keys()), "不认识的文件不碰"
    client = Client(server, repository.current_root, tmp_path).sync()
    assert package_versions(client.catalog()) == {FUNCTION_ID: {"1.0.0": "published"}}
    assert client.revocations() == []


async def test_leftovers_of_failed_publishes_are_removed_too(job_context: JobContext) -> None:
    now = utcnow()
    repository = await open_repository(job_context, published=False)
    repository.at(now - timedelta(days=8))
    await repository.publish()
    await repository.approve(function_package())
    repository.storage.fail_puts.add("metadata/timestamp.json")
    with pytest.raises(OSError, match="模拟"):
        await repository.publish()
    repository.storage.fail_puts.clear()
    assert "metadata/2.targets.json" in repository.public_keys()
    assert len(_document_keys(repository)) == 3

    repository.at(now)
    await repository.publish()
    kept = repository.public_keys("metadata/")
    assert "metadata/2.targets.json" not in kept
    assert {"metadata/1.targets.json", "metadata/3.targets.json"} <= set(kept), "第 1 版刚被替换"
    assert len(_document_keys(repository)) == 3, "第 2 版的目录跟着删了，第 1 版的还在"


async def test_retention_does_not_touch_package_files(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """在架的制品不管多旧都留着；撤回的也留着。"""
    now = utcnow()
    repository = await open_repository(job_context, published=False)
    repository.at(now - timedelta(days=20))
    old = function_package()
    version_id = await repository.approve(old)
    await repository.publish()
    await repository.request(version_id, VersionStatus.WITHDRAWN)
    repository.at(now - timedelta(days=10))
    await repository.approve(function_package(function_manifest(version="1.1.0")))
    await repository.publish()
    repository.at(now)
    await repository.resign()
    client = Client(server, repository.current_root, tmp_path).sync()
    artifact = f"packages/{FUNCTION_ID}/1.0.0/echo-tool-1.0.0.agentpkg"
    assert client.download(artifact) == old
    assert package_versions(client.catalog()) == {
        FUNCTION_ID: {"1.1.0": "published", "1.0.0": "withdrawn"}
    }
