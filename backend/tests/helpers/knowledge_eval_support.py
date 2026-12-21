"""评测作业（第二轮 T3）测试的辅助：worker 上下文、直接写表造用例和作业、读改作业行。

任务不走 Celery：测试直接 await eval_runs 里的函数，投递的任务记在 RecordingTaskQueue 里。
时间一律用数据库的 now() 推算（func.now() ± 间隔），不受本机和容器时钟差的影响。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.schemas.eval import EvalRunStatus
from app.knowledge.tables import EvalCaseTable, EvalRunTable
from app.knowledge.text import paragraph_sha
from tests.helpers.knowledge_fakes import FakeModelHub, FakeObjectStorage, RecordingTaskQueue
from tests.helpers.knowledge_retrieval_corpus import MANUAL, SeededDoc

type Factory = async_sessionmaker[AsyncSession]

EVAL_REQUESTER = "u_eval"


def worker_context(
    factory: Factory, settings: Settings, hub: FakeModelHub, queue: RecordingTaskQueue
) -> KnowledgeWorkerContext:
    return KnowledgeWorkerContext(
        settings=settings,
        session_factory=factory,
        storage=FakeObjectStorage(),
        queue=queue,
        model_hub_factory=lambda _session: hub,
    )


@dataclass
class EvalHarness:
    factory: Factory
    settings: Settings
    hub: FakeModelHub
    queue: RecordingTaskQueue = field(default_factory=RecordingTaskQueue)

    @property
    def ctx(self) -> KnowledgeWorkerContext:
        return worker_context(self.factory, self.settings, self.hub, self.queue)


async def insert_case(
    factory: Factory, kb_id: uuid.UUID, question: str, pairs: Sequence[tuple[uuid.UUID, str]]
) -> uuid.UUID:
    async with factory() as session:
        row = EvalCaseTable(
            kb_id=kb_id,
            question=question,
            expected_paragraph_ids=[pid for pid, _ in pairs],
            expected_paragraph_shas=[sha for _, sha in pairs],
            created_by=EVAL_REQUESTER,
        )
        session.add(row)
        await session.commit()
        return row.id


async def insert_manual_cases(factory: Factory, doc: SeededDoc) -> list[uuid.UUID]:
    """每段一条用例，问题就是段落正文。"""
    return [
        await insert_case(factory, doc.kb_id, content, [(pid, paragraph_sha(content))])
        for content, pid in zip(MANUAL, doc.paragraph_ids, strict=True)
    ]


async def insert_run(
    factory: Factory,
    kb_id: uuid.UUID,
    *,
    status: EvalRunStatus = EvalRunStatus.QUEUED,
    **fields: Any,
) -> uuid.UUID:
    """直接写一条作业行；fields 可以覆盖任意列（attempts、report、created_at 等）。"""
    values: dict[str, Any] = {"requested_by": EVAL_REQUESTER, "attempts": 0} | fields
    async with factory() as session:
        row = EvalRunTable(kb_id=kb_id, status=status.value, **values)
        session.add(row)
        await session.commit()
        return row.id


async def load_run(factory: Factory, run_id: uuid.UUID) -> EvalRunTable:
    async with factory() as session:
        row = await session.get(EvalRunTable, run_id)
    assert row is not None
    return row


async def run_ids_of(factory: Factory, kb_id: uuid.UUID) -> set[uuid.UUID]:
    async with factory() as session:
        stmt = select(EvalRunTable.id).where(EvalRunTable.kb_id == kb_id)
        return set((await session.execute(stmt)).scalars().all())


async def set_run(factory: Factory, run_id: uuid.UUID, **values: Any) -> None:
    async with factory() as session:
        stmt = update(EvalRunTable).where(EvalRunTable.id == run_id).values(**values)
        await session.execute(stmt)
        await session.commit()


def db_ago(delta: timedelta) -> Any:
    """数据库时间 now() - delta，写进 updated_at、lease_until 等列。"""
    return func.now() - delta


async def expire_lease(factory: Factory, run_id: uuid.UUID) -> None:
    """模拟执行中崩溃、租约到期：认领时间和租约都推到过去。"""
    await set_run(
        factory,
        run_id,
        lease_until=db_ago(timedelta(minutes=1)),
        updated_at=db_ago(timedelta(minutes=31)),
    )
