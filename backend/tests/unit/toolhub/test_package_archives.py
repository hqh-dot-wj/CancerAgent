"""对象存储里的制品（docs/design/store-v1.md 7.1；app/toolhub/packages/archives.py）。

- 每次读出来都核对 sha256；不符、没有、太大、存储出错或没反应都抛 ArchiveUnavailableError，失败不
  缓存；
- 对象键带着版本行的 id，每装一次都不同，最长的也存得下；
- 进程内的缓存合计不超过 64 MiB，满了先丢最久没用的；
- 同时读同一个制品只下载一次，其中一个等的人被取消不影响别人。
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field

import pytest

from app.toolhub.package_tables import OBJECT_KEY_MAX_LENGTH
from app.toolhub.packages import archives as module
from app.toolhub.packages.archives import CACHE_MAX_BYTES, ObjectArchives, archive_object_key
from app.toolhub.packages.ports import ArchiveUnavailableError
from app.toolhub.packages.rules.fields import NAME_MAX, NAMESPACE_MAX
from app.toolhub.packages.rules.limits import PACKAGE_MAX_BYTES
from app.toolhub.tables import ID_MAX_LENGTH, PACKAGE_VERSION_MAX_LENGTH
from tests.helpers.agentpkg import flip_byte, function_package
from tests.helpers.knowledge_fakes import FakeObjectStorage

pytestmark = pytest.mark.unit

KEY = archive_object_key("com.example/text-tools", "1.0.0", "pkv_1")
DATA = function_package().data
WAIT_SECONDS = 5


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _opened() -> asyncio.Event:
    event = asyncio.Event()
    event.set()
    return event


@dataclass
class Storage(FakeObjectStorage):
    """记下下载了哪些；gate 关上时下载停在半路；failing 里的键一碰就出错。"""

    downloads: list[str] = field(default_factory=list)
    started: asyncio.Event = field(default_factory=asyncio.Event)
    gate: asyncio.Event = field(default_factory=_opened)
    failing: set[str] = field(default_factory=set)

    async def get_bytes(self, key: str) -> bytes:
        self.downloads.append(key)
        self.started.set()
        await self.gate.wait()
        if key in self.failing:
            raise ConnectionError("storage.test 连不上")
        return await super().get_bytes(key)

    async def delete_object(self, key: str) -> None:
        if key in self.failing:
            raise ConnectionError("storage.test 连不上")
        await super().delete_object(key)


# ---------------------------------------------------------------- 对象键


def test_every_install_has_its_own_key() -> None:
    assert KEY == "packages/com.example/text-tools/1.0.0/pkv_1.agentpkg"
    assert archive_object_key("com.example/text-tools", "1.0.0", "pkv_2") != KEY


def test_the_longest_key_fits_the_column() -> None:
    package_id = f"{'n' * NAMESPACE_MAX}/{'p' * NAME_MAX}"
    version, row_id = "1" * PACKAGE_VERSION_MAX_LENGTH, "i" * ID_MAX_LENGTH
    assert len(archive_object_key(package_id, version, row_id)) <= OBJECT_KEY_MAX_LENGTH


# ---------------------------------------------------------------- 存、读、核对


async def test_an_archive_is_downloaded_once() -> None:
    storage = Storage()
    archives = ObjectArchives(storage)
    await archives.save(KEY, DATA)

    assert await archives.read(KEY, _sha256(DATA)) == DATA
    assert await archives.read(KEY, _sha256(DATA)) == DATA

    assert storage.downloads == [KEY]
    assert storage.objects[KEY].content_type == "application/zip"


async def test_changed_content_is_refused_until_it_is_right_again() -> None:
    storage = Storage()
    archives = ObjectArchives(storage)
    storage.upload(KEY, flip_byte(DATA))

    for _ in range(2):
        with pytest.raises(ArchiveUnavailableError):
            await archives.read(KEY, _sha256(DATA))
    storage.upload(KEY, DATA)

    assert await archives.read(KEY, _sha256(DATA)) == DATA


async def test_a_missing_object_or_a_failing_storage_is_unavailable() -> None:
    storage = Storage(failing={"broken"})
    storage.upload("broken", DATA)

    for archives in (ObjectArchives(storage), ObjectArchives(None)):
        for key in (KEY, "broken"):
            with pytest.raises(ArchiveUnavailableError):
                await archives.read(key, _sha256(DATA))


async def test_an_object_over_the_limit_is_not_downloaded() -> None:
    storage = Storage()
    oversize = b"\x00" * (PACKAGE_MAX_BYTES + 1)
    storage.upload(KEY, oversize)

    with pytest.raises(ArchiveUnavailableError):
        await ObjectArchives(storage).read(KEY, _sha256(oversize))
    with pytest.raises(ValueError, match="超过"):
        await ObjectArchives(storage).save("other", oversize)

    assert storage.downloads == []
    assert "other" not in storage.objects


async def test_a_storage_that_never_answers_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "READ_TIMEOUT_SECONDS", 0.05)
    storage = Storage(gate=asyncio.Event())
    storage.upload(KEY, DATA)

    async with asyncio.timeout(WAIT_SECONDS):
        with pytest.raises(ArchiveUnavailableError):
            await ObjectArchives(storage).read(KEY, _sha256(DATA))


async def test_saving_or_deleting_without_a_storage_is_unavailable() -> None:
    archives = ObjectArchives(None)

    with pytest.raises(ArchiveUnavailableError):
        await archives.save(KEY, DATA)
    with pytest.raises(ArchiveUnavailableError):
        await archives.delete([KEY])
    await archives.delete([])


async def test_one_failed_delete_does_not_stop_the_others() -> None:
    storage = Storage(failing={"b"})
    for key in ("a", "b", "c"):
        storage.upload(key, DATA)

    with pytest.raises(ArchiveUnavailableError):
        await ObjectArchives(storage).delete(["a", "b", "c", "never-existed"])

    assert list(storage.objects) == ["b"]


# ---------------------------------------------------------------- 缓存


async def test_the_cache_drops_the_least_recently_used_over_64_mib() -> None:
    storage = Storage()
    archives = ObjectArchives(storage)
    fits = CACHE_MAX_BYTES // PACKAGE_MAX_BYTES
    items = {str(n): bytes([n]) * PACKAGE_MAX_BYTES for n in range(fits + 1)}
    for key, data in items.items():
        storage.upload(key, data)

    async def read(*keys: str) -> list[str]:
        """这几次读里真的下载了哪些。"""
        before = len(storage.downloads)
        for key in keys:
            assert await archives.read(key, _sha256(items[key])) == items[key]
        return storage.downloads[before:]

    first = [str(n) for n in range(fits)]
    assert CACHE_MAX_BYTES == 64 * 1024 * 1024
    assert await read(*first) == first
    assert await read(*first) == []  # 正好 64 MiB，都还在
    assert await read("0", str(fits)) == [str(fits)]  # 0 刚用过，被挤掉的是 1
    assert await read("0") == []
    assert await read("1") == ["1"]


# ---------------------------------------------------------------- 并发


async def test_concurrent_reads_share_one_download() -> None:
    storage = Storage(gate=asyncio.Event())
    storage.upload(KEY, DATA)
    archives = ObjectArchives(storage)

    async with asyncio.timeout(WAIT_SECONDS):
        reads = [asyncio.create_task(archives.read(KEY, _sha256(DATA))) for _ in range(5)]
        await storage.started.wait()
        storage.gate.set()
        found = await asyncio.gather(*reads)

    assert found == [DATA] * 5
    assert storage.downloads == [KEY]


async def test_a_cancelled_reader_does_not_break_the_others() -> None:
    storage = Storage(gate=asyncio.Event())
    storage.upload(KEY, DATA)
    archives = ObjectArchives(storage)

    async with asyncio.timeout(WAIT_SECONDS):
        first = asyncio.create_task(archives.read(KEY, _sha256(DATA)))
        await storage.started.wait()
        second = asyncio.create_task(archives.read(KEY, _sha256(DATA)))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        storage.gate.set()

        assert await second == DATA
    assert storage.downloads == [KEY]


async def test_a_failure_reaches_every_reader_and_is_forgotten() -> None:
    storage = Storage(gate=asyncio.Event(), failing={KEY})
    storage.upload(KEY, DATA)
    archives = ObjectArchives(storage)

    async with asyncio.timeout(WAIT_SECONDS):
        reads = [asyncio.create_task(archives.read(KEY, _sha256(DATA))) for _ in range(3)]
        await storage.started.wait()
        storage.gate.set()
        found = await asyncio.gather(*reads, return_exceptions=True)
    storage.failing.clear()

    assert [type(item) for item in found] == [ArchiveUnavailableError] * 3
    assert await archives.read(KEY, _sha256(DATA)) == DATA
    assert storage.downloads == [KEY, KEY]
