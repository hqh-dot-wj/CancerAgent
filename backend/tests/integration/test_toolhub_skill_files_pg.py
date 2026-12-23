"""技能工作区的导入、导出、释放和清理（docs/design/store-v1.md 10.1、10.5，真实 PostgreSQL）。

- 导入：要么全部写进 inputs/，要么一个都没有；
- 导出：outputs/ 下的文件一个一个写成对象，有一个没写成就都删掉；
- 运行结束后会话再留 24 小时；过期的先删对象再删行，对象没删成的下次再来，这期间又被用到的不删。
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.core.config import Settings
from app.core.storage import StoredObjectInfo, run_file_key, skill_workspace_key
from app.core.transport.generated.executor.v1.executor_pb2 import ExecuteRequest
from app.core.utils import utcnow
from app.toolhub.service import SkillInputFile
from app.toolhub.skill_tables import SkillWorkspaceTable
from app.toolhub.skills import purging
from app.toolhub.skills.objects import SkillObjects
from app.toolhub.skills.purging import purge_expired_sessions
from app.toolhub.skills.sessions import RELEASED_RETENTION, lock_name
from app.toolhub.skills.snapshot import WORKSPACE_MAX_BYTES, Workspace, pack
from app.toolhub.skills.transfer import OUTPUT_FILES_MAX
from tests.helpers.knowledge_fakes import FakeObjectStorage
from tests.helpers.toolhub_skill_fakes import (
    RUN,
    SESSION,
    Factory,
    SkillRig,
    StallingStorage,
    skill_rig,
)

pytestmark = pytest.mark.integration

WAIT_SECONDS = 10
WEEK = timedelta(days=7)


# ---------------------------------------------------------------- 导入


def _input(rig: SkillRig, name: str, content: bytes) -> SkillInputFile:
    """放进对象存储的一个输入文件。"""
    key = f"runs/run_0/files/{len(rig.storage.objects)}"
    rig.storage.upload(key, content)
    return SkillInputFile(name, key, len(content), hashlib.sha256(content).hexdigest())


async def test_input_files_are_there_for_the_scripts(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    seen: list[dict[str, bytes]] = []

    async def script(_request: ExecuteRequest, workspace: Workspace) -> None:
        seen.append(dict(workspace.files))

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        files = [_input(rig, "reports/a.txt", b"1"), _input(rig, "b.txt", b"2")]
        first = await rig.service.import_skill_files(files, rig.ctx())
        second = await rig.service.import_skill_files([_input(rig, "b.txt", b"3")], rig.ctx())
        nothing = await rig.service.import_skill_files([], rig.ctx())
        await rig.run()
        row = await rig.row()

    assert (first.status, first.paths) == ("succeeded", ("inputs/reports/a.txt", "inputs/b.txt"))
    assert (second.status, second.paths) == ("succeeded", ("inputs/b-2.txt",))
    assert (nothing.status, nothing.paths) == ("succeeded", ())
    assert seen == [
        {"inputs/reports/a.txt": b"1", "inputs/b.txt": b"2", "inputs/b-2.txt": b"3"},
    ]
    assert row is not None and row.seq == 2


async def test_an_input_that_does_not_fit_leaves_nothing_behind(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings) as rig:
        good = _input(rig, "a.txt", b"x")
        cases = [
            (replace(good, name="../a.txt"), "TOOL_ARGUMENTS_INVALID", "有空段、. 或 .."),
            (replace(good, object_key="runs/none"), "TOOL_FAILED", "已经没有要用的文件"),
            (replace(good, sha256="0" * 64), "TOOL_FAILED", "内容和记录的不符"),
            (replace(good, size=2), "TOOL_FAILED", "内容和记录的不符"),
            (replace(good, size=WORKSPACE_MAX_BYTES), "TOOL_FAILED", "文件合计超过 64 MiB"),
        ]
        results = [
            await rig.service.import_skill_files([good, bad], rig.ctx()) for bad, _, _ in cases
        ]
        row = await rig.row()

    for result, (_, code, reason) in zip(results, cases, strict=True):
        assert (result.status, result.paths, result.error_code) == ("failed", (), code)
        assert reason in (result.error_message or "")
    assert row is None


async def test_importing_waits_for_the_session_until_the_run_ends(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings) as rig:
        assert rig.locks is not None
        files = [_input(rig, "a.txt", b"x")]
        async with rig.locks.acquire(lock_name(SESSION)):
            result = await rig.service.import_skill_files(files, rig.ctx(seconds=0.3))

    assert (result.status, result.error_code) == ("failed", "TOOL_TIMEOUT")


@pytest.mark.parametrize("missing", ["with_locks", "with_storage"])
async def test_importing_needs_redis_and_storage(
    pg_session_factory: Factory, test_settings: Settings, missing: str
) -> None:
    async with skill_rig(pg_session_factory, test_settings, **{missing: False}) as rig:
        result = await rig.service.import_skill_files([_input(rig, "a.txt", b"x")], rig.ctx())

    assert (result.status, result.error_code) == ("failed", "TOOL_FAILED")
    assert (result.error_message or "").startswith("没有配置")


# ---------------------------------------------------------------- 导出


def _writes(files: dict[str, bytes]) -> Any:
    async def script(_request: ExecuteRequest, workspace: Workspace) -> None:
        for path, content in files.items():
            workspace.write(path, content)

    return script


async def test_outputs_become_files_of_the_run(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    script = _writes(
        {
            "outputs/图表/b.png": b"\x89PNG",
            "outputs/a.csv": b"a,b\n",
            "outputs/noext": b"x",
            "notes.txt": b"not an output",
            "outputs2/c.txt": b"not an output",
        }
    )
    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        await rig.run()
        exported = await rig.service.export_skill_files(rig.ctx())

    assert (exported.status, exported.skipped) == ("succeeded", 0)
    assert [(item.name, item.mime_type, item.size) for item in exported.files] == [
        ("a.csv", "text/csv", 4),
        ("noext", "application/octet-stream", 1),
        ("图表/b.png", "image/png", 4),
    ]
    for item in exported.files:
        assert item.id.startswith("rf_")
        assert item.object_key == run_file_key(RUN, item.id)
        stored = rig.storage.objects[item.object_key]
        assert hashlib.sha256(stored.data).hexdigest() == item.sha256
        assert stored.content_type == item.mime_type
    assert rig.keys(f"runs/{RUN}/files/") == sorted(item.object_key for item in exported.files)


async def test_outputs_without_a_usable_name_get_one(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """只有空白的文件名合法，下载时却没有名字可用；目录留着，内容不动。"""
    script = _writes({"outputs/ ": b"1", "outputs/图表/\u3000": b"2", "outputs/图表/ .": b"3"})

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        await rig.run()
        exported = await rig.service.export_skill_files(rig.ctx())

    contents = [(item.name, rig.storage.objects[item.object_key].data) for item in exported.files]
    # 按路径排：空格在全角空格前面
    assert contents == [("未命名", b"1"), ("图表/未命名", b"3"), ("图表/未命名", b"2")]


async def test_only_the_first_twenty_outputs_are_taken(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    names = [f"{index:02}.txt" for index in range(OUTPUT_FILES_MAX + 3)]
    script = _writes({f"outputs/{name}": b"x" for name in reversed(names)})

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        await rig.run()
        exported = await rig.service.export_skill_files(rig.ctx())

    assert [item.name for item in exported.files] == names[:OUTPUT_FILES_MAX]
    assert exported.skipped == 3
    assert len(rig.keys(f"runs/{RUN}/files/")) == OUTPUT_FILES_MAX


async def test_nothing_to_export_is_not_a_failure(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings, _writes({"a.txt": b"x"})) as rig:
        no_workspace = await rig.service.export_skill_files(rig.ctx())
        await rig.run()
        no_outputs = await rig.service.export_skill_files(rig.ctx())

    for exported in (no_workspace, no_outputs):
        assert (exported.status, exported.files, exported.skipped) == ("succeeded", (), 0)


class _FailingStorage(FakeObjectStorage):
    """第三个产出文件写不进去。"""

    async def put_bytes(self, key: str, data: bytes, **options: Any) -> StoredObjectInfo:
        files = [item for item in self.objects if item.startswith(f"runs/{RUN}/files/")]
        if key.startswith(f"runs/{RUN}/files/") and len(files) == 2:
            raise OSError("connection reset")
        return await super().put_bytes(key, data, **options)


async def test_a_failed_export_takes_back_what_it_wrote(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    script = _writes({f"outputs/{index}.txt": b"x" for index in range(6)})
    storage = _FailingStorage()

    async with skill_rig(pg_session_factory, test_settings, script, storage=storage) as rig:
        await rig.run()
        exported = await rig.service.export_skill_files(rig.ctx())

    assert (exported.status, exported.files, exported.error_code) == ("failed", (), "TOOL_FAILED")
    assert exported.error_message == "往对象存储写文件失败，请稍后再试"
    assert rig.keys(f"runs/{RUN}/files/") == []
    assert (rig.snapshots(), len(rig.keys())) == ([1], 1)  # 工作区还在


async def test_a_cancelled_export_takes_back_what_it_wrote(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    script = _writes({f"outputs/{index}.txt": b"x" for index in range(6)})
    storage = StallingStorage(stall_from=3)  # 第一次写的是工作区的快照

    async with skill_rig(pg_session_factory, test_settings, script, storage=storage) as rig:
        await rig.run()
        async with asyncio.timeout(WAIT_SECONDS):
            exporting = asyncio.create_task(rig.service.export_skill_files(rig.ctx()))
            await storage.stalled.wait()
            exporting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await exporting

    assert (rig.snapshots(), len(rig.keys())) == ([1], 1)


async def test_an_import_that_ran_out_of_time_leaves_nothing_behind(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    storage = StallingStorage()
    async with skill_rig(pg_session_factory, test_settings, storage=storage) as rig:
        files = [_input(rig, "a.txt", b"x")]
        async with asyncio.timeout(WAIT_SECONDS):
            result = await rig.service.import_skill_files(files, rig.ctx(seconds=0.5))
        row = await rig.row()

    assert (result.status, result.error_code) == ("failed", "TOOL_TIMEOUT")
    assert storage.stalled.is_set()
    assert row is None
    assert rig.keys(f"runs/{RUN}/") == []


async def test_a_lost_snapshot_is_a_failure(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings, _writes({"a.txt": b"x"})) as rig:
        await rig.run()
        rig.storage.objects.pop(*rig.keys())
        exported = await rig.service.export_skill_files(rig.ctx())
        read = await rig.read("/workspace/a.txt")
        ran = await rig.run()

    assert (exported.status, exported.error_code) == ("failed", "TOOL_FAILED")
    assert (read.error_code, ran.error_code) == ("TOOL_FAILED", "TOOL_FAILED")
    assert len(rig.executor.requests) == 1  # 工作区读不出来，不会从空的开始跑


# ---------------------------------------------------------------- 释放和清理


async def _add_sessions(
    rig: SkillRig, expires_at: datetime, *keys: str, run_id: str = RUN, seq: int = 1
) -> None:
    """直接写库里的行和对象：每个会话两份快照。"""
    now = utcnow()
    for key in keys:
        for kept in (seq, seq + 1):
            object_key = skill_workspace_key(run_id, key, kept, "test")
            rig.storage.upload(object_key, pack(Workspace()))
    async with rig.factory() as session:
        session.add_all(
            SkillWorkspaceTable(
                session_key=key,
                run_id=run_id,
                seq=seq + 1,
                object_key=skill_workspace_key(run_id, key, seq + 1, "test"),
                size=1,
                file_count=0,
                updated_at=now,
                expires_at=expires_at,
            )
            for key in keys
        )
        await session.commit()


async def test_sessions_of_an_ended_run_are_kept_for_a_day(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings) as rig:
        now = utcnow()
        soon = now + timedelta(minutes=5)
        await _add_sessions(rig, now + WEEK, "a-1", "b-1")
        await _add_sessions(rig, soon, "c-1")
        await _add_sessions(rig, now + WEEK, "d-1", run_id="run_2")

        await rig.service.release_skill_sessions(RUN)
        rows = [await rig.row(key) for key in ("a-1", "b-1", "c-1", "d-1")]

    left = [row.expires_at - now for row in rows if row is not None]
    assert len(left) == 4
    assert all(abs(item - RELEASED_RETENTION) < timedelta(minutes=1) for item in left[:2])
    assert left[2] == soon - now  # 本来更早过期的，不往后延
    assert left[3] == WEEK  # 别的运行的不动


async def _purge(rig: SkillRig, now: datetime | None = None) -> tuple[int, int]:
    objects = SkillObjects(rig.storage)
    report = await purge_expired_sessions(rig.factory, objects, now=now or utcnow())
    return report.purged, report.left


async def _rows(rig: SkillRig, keys: Sequence[str]) -> list[str]:
    return [key for key in keys if await rig.row(key) is not None]


async def test_expired_sessions_are_purged_with_their_snapshots(
    pg_session_factory: Factory, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一批接一批，直到没有过期的；没过期的、名字以它开头的别的会话都不动。"""
    monkeypatch.setattr(purging, "BATCH_SIZE", 2)
    now = utcnow()
    expired = [f"step_{index}-1" for index in range(5)]

    async with skill_rig(pg_session_factory, test_settings) as rig:
        await _add_sessions(rig, now - timedelta(seconds=1), *expired)
        await _add_sessions(rig, now + timedelta(hours=1), "step_1-10")

        report = await _purge(rig, now)
        left = await _rows(rig, [*expired, "step_1-10"])

    assert report == (5, 0)
    assert left == ["step_1-10"]
    assert (rig.snapshots("step_1-10"), len(rig.keys())) == ([1, 2], 2)


class _StickyStorage(FakeObjectStorage):
    """stuck 里的会话删不掉对象。"""

    stuck: tuple[str, ...] = ()

    async def delete_prefix(self, prefix: str) -> int:
        if any(f"/{key}/" in prefix for key in self.stuck):
            raise OSError("connection reset")
        return await super().delete_prefix(prefix)


async def test_a_session_whose_snapshots_remain_is_left_for_next_time(
    pg_session_factory: Factory, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(purging, "BATCH_SIZE", 2)
    now = utcnow()
    keys = ["a-1", "b-1", "c-1", "d-1"]
    storage = _StickyStorage()

    async with skill_rig(pg_session_factory, test_settings, storage=storage) as rig:
        for index, key in enumerate(keys):
            await _add_sessions(rig, now - timedelta(minutes=10 - index), key)
        storage.stuck = ("b-1",)
        first = await _purge(rig, now)
        after_first = await _rows(rig, keys)
        storage.stuck = ()
        second = await _purge(rig, now)
        after_second = await _rows(rig, keys)

    assert (first, after_first) == ((3, 1), ["b-1"])  # 后面的照样清
    assert (second, after_second) == ((1, 0), [])
    assert rig.keys() == []


async def test_nothing_is_tried_again_when_the_storage_is_down(
    pg_session_factory: Factory, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(purging, "BATCH_SIZE", 2)
    now = utcnow()
    keys = ["a-1", "b-1", "c-1", "d-1"]
    storage = _StickyStorage()
    storage.stuck = tuple(keys)

    async with skill_rig(pg_session_factory, test_settings, storage=storage) as rig:
        await _add_sessions(rig, now - timedelta(seconds=1), *keys)
        report = await _purge(rig, now)
        left = await _rows(rig, keys)

    assert report == (0, 2)  # 第一批全没删成就停
    assert left == keys


async def test_a_session_used_again_meanwhile_is_not_deleted(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """删对象的时候又写了新的一份：行留着。"""

    class Reviving(FakeObjectStorage):
        async def delete_prefix(self, prefix: str) -> int:
            deleted = await super().delete_prefix(prefix)
            async with pg_session_factory() as session:
                row = await session.get(SkillWorkspaceTable, "a-1")
                assert row is not None
                row.seq, row.expires_at = 3, utcnow() + WEEK
                await session.commit()
            return deleted

    now = utcnow()
    async with skill_rig(pg_session_factory, test_settings, storage=Reviving()) as rig:
        await _add_sessions(rig, now - timedelta(seconds=1), "a-1")
        report = await _purge(rig, now)
        row = await rig.row("a-1")

    assert report == (0, 0)
    assert row is not None and row.seq == 3
