"""技能用的对象存储、输入文件放进工作区时的名字、清理任务的壳（docs/design/store-v1.md 10.1）。

读写工作区、清理的完整流程要库，在 tests/integration/test_toolhub_skill_files_pg.py。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.storage import ObjectsNotDeletedError, StoredObjectInfo
from app.core.worker_runtime import shutdown_worker_runtime
from app.toolhub import tasks
from app.toolhub.service import SkillInputFile
from app.toolhub.skills import objects as objects_module
from app.toolhub.skills.errors import (
    SkillArgumentsError,
    WorkspaceTooLargeError,
    WorkspaceUnavailableError,
)
from app.toolhub.skills.objects import SkillObjects
from app.toolhub.skills.purging import PurgeReport
from app.toolhub.skills.snapshot import WORKSPACE_MAX_FILES, Workspace, unpack
from app.toolhub.skills.transfer import add_inputs
from tests.helpers.knowledge_fakes import FakeObjectStorage
from worker.beat_schedule import BEAT_SCHEDULE

pytestmark = pytest.mark.unit

WAIT_SECONDS = 5


class BrokenStorage(FakeObjectStorage):
    """读写都出错；gate 给了就一直等，像连不上的存储。"""

    gate: asyncio.Event | None = None

    async def _broken(self) -> None:
        if self.gate is not None:
            await self.gate.wait()
        raise OSError("connection reset")

    async def get_bytes(self, key: str) -> bytes:
        await self._broken()
        return b""

    async def put_bytes(self, key: str, data: bytes, **options: Any) -> StoredObjectInfo:
        await self._broken()
        raise AssertionError

    async def delete_object(self, key: str) -> None:
        await self._broken()

    async def list_keys(self, prefix: str) -> list[str]:
        await self._broken()
        return []

    async def delete_prefix(self, prefix: str) -> int:
        await self._broken()
        return 0


# ---------------------------------------------------------------- 对象存储


async def test_without_storage_nothing_works_and_says_why() -> None:
    objects = SkillObjects(None)

    for attempt in (objects.read("a"), objects.write("a", b"", media_type="text/plain")):
        with pytest.raises(WorkspaceUnavailableError, match="没有配置对象存储"):
            await attempt


async def test_failures_are_explained_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    objects = SkillObjects(BrokenStorage())

    with caplog.at_level(logging.ERROR):
        with pytest.raises(WorkspaceUnavailableError, match="从对象存储读文件失败"):
            await objects.read("runs/1/a")
        with pytest.raises(WorkspaceUnavailableError, match="往对象存储写文件失败"):
            await objects.write("runs/1/a", b"", media_type="text/plain")
        with pytest.raises(WorkspaceUnavailableError, match="已经没有要用的文件") as missing:
            await SkillObjects(FakeObjectStorage()).read("runs/1/a")

    assert "runs/1/a" not in str(missing.value)  # 对象键只进日志
    assert [record.message for record in caplog.records] == [
        "toolhub.skill.read_failed",
        "toolhub.skill.write_failed",
        "toolhub.skill.object_missing",
    ]


async def test_a_storage_that_does_not_answer_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(objects_module, "STORAGE_SECONDS", 0.02)
    storage = BrokenStorage()
    storage.gate = asyncio.Event()
    objects = SkillObjects(storage)

    async with asyncio.timeout(WAIT_SECONDS):
        with pytest.raises(WorkspaceUnavailableError):
            await objects.read("a")
        await objects.discard(["a", "b"])
        await objects.discard_from("runs/1/", lambda _key: True)
        assert await objects.clear("runs/1/") is False


async def test_deleting_is_only_logged_when_it_fails(caplog: pytest.LogCaptureFixture) -> None:
    objects = SkillObjects(BrokenStorage())

    with caplog.at_level(logging.WARNING):
        await objects.discard(["a", "b"])
        assert await objects.clear("runs/1/") is False
        await objects.discard_from("runs/1/", lambda _key: True)

    failed = ["toolhub.skill.delete_failed"] * 3
    assert [record.message for record in caplog.records] == [*failed, "toolhub.skill.list_failed"]


async def test_only_the_unwanted_objects_under_a_prefix_are_deleted() -> None:
    storage = FakeObjectStorage()
    for key in ("runs/1/a", "runs/1/b", "runs/10/a"):
        storage.upload(key, b"")

    await SkillObjects(storage).discard_from("runs/1/", lambda key: key.endswith("a"))

    assert sorted(storage.objects) == ["runs/1/b", "runs/10/a"]


async def test_a_prefix_is_clear_only_when_nothing_is_left() -> None:
    """本来就没有对象的也算删干净；批量删除里个别没删掉的不算。"""

    class Sticky(FakeObjectStorage):
        async def delete_prefix(self, prefix: str) -> int:
            raise ObjectsNotDeletedError([f"{prefix}a"], {"AccessDenied"})

    storage = FakeObjectStorage()
    storage.upload("runs/1/a", b"")
    storage.upload("runs/10/a", b"")

    assert await SkillObjects(storage).clear("runs/1/") is True
    assert await SkillObjects(storage).clear("runs/2/") is True
    assert list(storage.objects) == ["runs/10/a"]
    assert await SkillObjects(Sticky()).clear("runs/1/") is False


# ---------------------------------------------------------------- 输入文件的名字


def _names(existing: Workspace, *names: str) -> tuple[Workspace, tuple[str, ...]]:
    """依次写进 existing：（写进以后的工作区，各自的路径）。内容就是传入的名字。"""
    files = [
        SkillInputFile(name, f"key/{name}", len(name.encode()), hashlib.sha256().hexdigest())
        for name in names
    ]
    snapshot, paths = add_inputs(existing.snapshot().data, files, [n.encode() for n in names])
    return unpack(snapshot.data), paths


def test_same_names_get_a_number_in_order() -> None:
    existing = Workspace()
    existing.write("inputs/b.txt", b"old")

    workspace, paths = _names(existing, "a.txt", "a.txt", "a.txt", "b.txt", "data/a.txt", "a")

    assert paths == (
        "inputs/a.txt",
        "inputs/a-2.txt",
        "inputs/a-3.txt",
        "inputs/b-2.txt",
        "inputs/data/a.txt",
        "inputs/a",
    )
    assert workspace.files["inputs/b.txt"] == b"old"
    assert workspace.files["inputs/a-3.txt"] == b"a.txt"


def test_a_name_never_collides_with_a_directory_or_a_file_above() -> None:
    existing = Workspace(dirs={"inputs", "inputs/reports.d"})
    existing.write("inputs/reports", b"a file")

    workspace, paths = _names(existing, "reports.d", "reports/a.txt", "reports/b.txt")

    assert paths == ("inputs/reports-2.d", "inputs/reports-2/a.txt", "inputs/reports-2/b.txt")
    assert workspace.files["inputs/reports"] == b"a file"


def test_inputs_go_next_to_a_file_that_took_the_name() -> None:
    existing = Workspace()
    existing.write("inputs", b"a file")

    workspace, paths = _names(existing, "a.txt")

    assert paths == ("inputs-2/a.txt",)
    assert workspace.files["inputs"] == b"a file"


def test_a_number_can_make_a_name_too_long() -> None:
    longest = "x" * 251 + ".txt"

    with pytest.raises(SkillArgumentsError, match="有一段超过 255 字节"):
        _names(Workspace(), longest, longest)


def test_inputs_count_toward_the_limits_of_the_workspace() -> None:
    existing = Workspace()
    for index in range(WORKSPACE_MAX_FILES):
        existing.write(f"{index}.txt", b"")

    with pytest.raises(WorkspaceTooLargeError, match="文件超过 1000 个"):
        _names(existing, "a.txt")


# ---------------------------------------------------------------- 清理任务


def test_expired_sessions_are_purged_every_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[tuple[object, SkillObjects, datetime]] = []

    async def purge(factory: object, objects: SkillObjects, *, now: datetime) -> PurgeReport:
        given.append((factory, objects, now))
        return PurgeReport(purged=3, left=1)

    storage = FakeObjectStorage()
    resources = SimpleNamespace(db=SimpleNamespace(session_factory="factory"), storage=storage)
    monkeypatch.setattr(tasks, "worker_resources", lambda: resources)
    monkeypatch.setattr(tasks, "purge_expired_sessions", purge)
    entry = BEAT_SCHEDULE["toolhub-purge-skill-workspaces"]

    try:
        assert tasks.purge_skill_workspaces() == {"purged": 3, "left": 1}
    finally:
        shutdown_worker_runtime()

    ((factory, objects, now),) = given
    assert (factory, objects.require()) == ("factory", storage)
    assert now.tzinfo is not None
    assert entry["task"] == "app.toolhub.tasks.purge_skill_workspaces"
    assert entry["schedule"] == timedelta(hours=1)
