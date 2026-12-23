"""产出文件的定时清理（docs/design/store-v1.md 10.5），PostgreSQL，对象存储用替身。

- 过了保留期的：删对象、写 purged_at，行留着；没到期的、已经清过的不动；
- 运行已经删掉的：没到期也删，连行一起；对象早就清掉的只删行；
- 先删对象再改行：对象没删成时行不动，下一次接着清；
- 一批一个事务，一次最多跑 PURGE_MAX_BATCHES 批，剩下的留给下一次。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.storage import ObjectsNotDeletedError, run_file_key
from app.core.utils import utcnow
from app.runtime import tasks
from app.runtime.enums import RunStatus
from app.runtime.tables import RunFileTable
from app.runtime.tasks import FilePurgeReport, purge_expired_run_files, purge_expired_runs
from tests.helpers.agent_seed import seed_agent, seed_run

pytestmark = pytest.mark.integration

OWNER = "usr_owner"
DAY = timedelta(days=1)

Factory = async_sessionmaker[AsyncSession]


async def _rows(factory: Factory) -> dict[str, datetime | None]:
    """还在的行：id → purged_at。"""
    async with factory() as session:
        stmt = select(RunFileTable.id, RunFileTable.purged_at)
        return {row.id: row.purged_at for row in (await session.execute(stmt)).all()}


@dataclass
class Objects:
    """对象存储的替身：按批记下删了哪些键，和删的那一刻库里还有哪些行没标清理。"""

    factory: Factory
    error: Exception | None = None
    batches: list[list[str]] = field(default_factory=list)
    unmarked: list[set[str]] = field(default_factory=list)

    async def delete_objects(self, keys: Sequence[str]) -> None:
        rows = await _rows(self.factory)
        self.batches.append(sorted(key.rsplit("/", 1)[-1] for key in keys))
        self.unmarked.append({file_id for file_id, purged in rows.items() if purged is None})
        if self.error is not None:
            raise self.error


async def _run(factory: Factory, *, age: timedelta = timedelta()) -> uuid.UUID:
    async with factory() as session:
        agent = await seed_agent(session, owner_id=OWNER)
        run = await seed_run(session, agent, created_by=OWNER, status=RunStatus.SUCCEEDED)
        run.created_at = utcnow() - age
        await session.commit()
    return run.id


async def _file(
    factory: Factory,
    file_id: str,
    run_id: uuid.UUID,
    *,
    expires_in: timedelta,
    purged_at: datetime | None = None,
) -> None:
    async with factory() as session:
        session.add(
            RunFileTable(
                id=file_id,
                run_id=run_id,
                step_id=uuid.uuid4(),
                name="report.pdf",
                mime_type="application/pdf",
                size=1024,
                sha256="0" * 64,
                object_key=run_file_key(str(run_id), file_id),
                expires_at=utcnow() + expires_in,
                purged_at=purged_at,
            )
        )
        await session.commit()


async def test_expired_files_lose_the_object_and_keep_the_row(
    pg_session_factory: Factory,
) -> None:
    factory, objects = pg_session_factory, Objects(pg_session_factory)
    run_id, before = await _run(factory), utcnow() - DAY
    await _file(factory, "rf_old", run_id, expires_in=-DAY)
    await _file(factory, "rf_done", run_id, expires_in=-DAY, purged_at=before)
    await _file(factory, "rf_new", run_id, expires_in=DAY)

    now = utcnow()
    assert await purge_expired_run_files(factory, objects, now=now) == FilePurgeReport(1, 0)
    assert objects.batches == [["rf_old"]]
    # 删对象的时候行还没改
    assert objects.unmarked == [{"rf_old", "rf_new"}]
    assert await _rows(factory) == {"rf_old": now, "rf_done": before, "rf_new": None}
    # 清过的不再清
    assert await purge_expired_run_files(factory, objects, now=now) == FilePurgeReport(0, 0)
    assert len(objects.batches) == 1


async def test_files_of_deleted_runs_go_with_their_rows(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    factory, objects = pg_session_factory, Objects(pg_session_factory)
    kept = await _run(factory)
    doomed = await _run(factory, age=DAY * (test_settings.runtime_run_retention_days + 1))
    await _file(factory, "rf_kept", kept, expires_in=DAY)
    await _file(factory, "rf_early", doomed, expires_in=DAY)
    await _file(factory, "rf_late", doomed, expires_in=-DAY)
    await _file(factory, "rf_done", doomed, expires_in=-DAY, purged_at=utcnow())
    # 运行还在的时候只按到期清；运行的清理先跑，它删掉的运行留下的文件接着就清
    await purge_expired_runs(factory, test_settings, now=utcnow())
    assert len(await _rows(factory)) == 4

    report = await purge_expired_run_files(factory, objects, now=utcnow())
    assert report == FilePurgeReport(expired=1, orphans=3)
    # 对象只删一次：到期那一步删过的、早就清掉的，不再交给对象存储
    assert objects.batches == [["rf_late"], ["rf_early"]]
    assert await _rows(factory) == {"rf_kept": None}


async def test_rows_stay_until_the_objects_are_gone(
    pg_session_factory: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    factory = pg_session_factory
    objects = Objects(factory, error=ConnectionError("存储连不上"))
    run_id = await _run(factory)
    await _file(factory, "rf_old", run_id, expires_in=-DAY)
    await _file(factory, "rf_orphan", uuid.uuid4(), expires_in=DAY)

    assert await purge_expired_run_files(factory, objects, now=utcnow()) == FilePurgeReport(0, 0)
    assert await _rows(factory) == {"rf_old": None, "rf_orphan": None}
    # 一类没删成就停下，不接着试同一批；另一类照样试
    assert objects.batches == [["rf_old"], ["rf_orphan"]]
    assert "产出文件的对象没删成" in caplog.text

    objects.error = None
    now = utcnow()
    assert await purge_expired_run_files(factory, objects, now=now) == FilePurgeReport(1, 1)
    assert await _rows(factory) == {"rf_old": now}


async def test_one_stuck_object_does_not_hold_back_the_rest(
    pg_session_factory: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    factory, run_id = pg_session_factory, await _run(pg_session_factory)
    stuck = run_file_key(str(run_id), "rf_stuck")
    objects = Objects(factory, error=ObjectsNotDeletedError([stuck], {"AccessDenied"}))
    await _file(factory, "rf_stuck", run_id, expires_in=-DAY * 2)
    await _file(factory, "rf_old", run_id, expires_in=-DAY)

    now = utcnow()
    assert await purge_expired_run_files(factory, objects, now=now) == FilePurgeReport(1, 0)
    assert await _rows(factory) == {"rf_stuck": None, "rf_old": now}
    assert "1 个留到下次" in caplog.text
    # 只剩删不掉的那个时停下，等下一次
    assert objects.batches == [["rf_old", "rf_stuck"], ["rf_stuck"]]


async def test_files_are_purged_in_batches(
    pg_session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory, objects = pg_session_factory, Objects(pg_session_factory)
    monkeypatch.setattr(tasks, "PURGE_BATCH_SIZE", 2)
    monkeypatch.setattr(tasks, "PURGE_MAX_BATCHES", 2)
    run_id = await _run(factory)
    for index in range(5):
        # 编号小的先到期，先清
        await _file(factory, f"rf_{index}", run_id, expires_in=-DAY * (5 - index))

    assert await purge_expired_run_files(factory, objects, now=utcnow()) == FilePurgeReport(4, 0)
    assert objects.batches == [["rf_0", "rf_1"], ["rf_2", "rf_3"]]
    # 每一批清完就提交：第二批开始时第一批已经标上了
    assert objects.unmarked[1] == {"rf_2", "rf_3", "rf_4"}
    assert await purge_expired_run_files(factory, objects, now=utcnow()) == FilePurgeReport(1, 0)
    assert objects.batches[2:] == [["rf_4"]]
