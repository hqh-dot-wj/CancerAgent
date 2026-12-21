"""换模型（K4）集成测试的辅助：worker 上下文、模拟入库与删除、读写集合与进度、驱动任务队列。

不经过 K2a 的入库代码：模拟写入时和生产一样先共享锁住知识库行，读出写集合，再给写集合里的
每个空间写向量，和分块同一个事务提交（第 7 节的不变量）；删除先把文档标成 deleting，再删分块。
任务不走 Celery：drive 从 RecordingTaskQueue 取出投递的任务，直接调阶段函数。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge import task_names
from app.knowledge.enums import DocumentStatus
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.schemas.spaces import MigrationStartIn
from app.knowledge.spaces import backfill, maintenance, service, verify
from app.knowledge.spaces.service import KbTarget, SpaceRequest
from app.knowledge.spaces.verify import (
    EvalComparison,
    EvalTarget,
    MigrationEvaluator,
    count_missing,
)
from app.knowledge.spaces.write_set import lock_write_set
from app.knowledge.tables import (
    ChunkTable,
    ChunkVectorTable,
    DocumentTable,
    KnowledgeBaseTable,
    ParagraphTable,
    SpaceMigrationTable,
)
from app.knowledge.vectors import SpaceLayout, ensure_space_partition, missing_chunks, write_vectors
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.knowledge_fakes import FakeModelHub, FakeObjectStorage, RecordingTaskQueue
from tests.helpers.knowledge_seed import (
    SEED_OWNER_ID,
    seed_chunks,
    seed_document,
    seed_kb,
    seed_vectors,
)

type Factory = async_sessionmaker[AsyncSession]

DIMS = 8
OLD_SPACE = 1
NEW_SPACE = 2
OTHER_SPACE = 3
NO_RETRY_DELAYS = (0.0, 0.0)
_BATCH = 10_000


def spaces_hub() -> FakeModelHub:
    hub = FakeModelHub()
    hub.add_space(OLD_SPACE, dims=DIMS)
    hub.add_space(NEW_SPACE, dims=DIMS, model_id="embed-new")
    hub.add_space(OTHER_SPACE, dims=DIMS, model_id="embed-other")
    return hub


def layout_of(hub: FakeModelHub, space_id: int) -> SpaceLayout:
    return SpaceLayout.from_space(hub.spaces[space_id])


def kb_target(kb_id: uuid.UUID) -> KbTarget:
    return KbTarget(id=kb_id, name="产品手册")


type Action[T] = Callable[[SpaceRequest, KbTarget, str], Awaitable[T]]


@dataclass
class SpacesHarness:
    """一套共用的替身：worker 上下文和直接调 service 的请求都用同一个队列、模型中心。"""

    factory: Factory
    settings: Settings
    hub: FakeModelHub
    queue: RecordingTaskQueue = field(default_factory=RecordingTaskQueue)
    audit: MemoryAuditSink = field(default_factory=MemoryAuditSink)
    actor_id: str = SEED_OWNER_ID

    @property
    def ctx(self) -> KnowledgeWorkerContext:
        hub = self.hub
        return KnowledgeWorkerContext(
            settings=self.settings,
            session_factory=self.factory,
            storage=FakeObjectStorage(),
            queue=self.queue,
            model_hub_factory=lambda _session: hub,
        )

    def request(self, session: AsyncSession) -> SpaceRequest:
        return SpaceRequest(
            session=session,
            audit=self.audit,
            queue=self.queue,
            settings=self.settings,
            actor_id=self.actor_id,
        )

    async def start(
        self, kb_id: uuid.UUID, *, to_space: int = NEW_SPACE, auto_switch: bool = False
    ) -> uuid.UUID:
        """不经过接口发起迁移，返回迁移 id。"""
        body = MigrationStartIn(target_space_id=to_space, auto_switch=auto_switch)
        async with self.factory() as session:
            migration = await service.start_migration(
                self.request(session), kb_target(kb_id), self.hub, body
            )
            return migration.id

    async def act[T](self, action: Action[T], kb_id: uuid.UUID, migration_id: uuid.UUID) -> T:
        """在自己的会话里执行一个接口动作（service.switch_migration、cancel_migration 等）。"""
        async with self.factory() as session:
            return await action(self.request(session), kb_target(kb_id), str(migration_id))

    async def switch(self, kb_id: uuid.UUID, migration_id: uuid.UUID) -> service.SwitchResult:
        async with self.factory() as session:
            return await service.switch_migration(
                self.request(session), kb_target(kb_id), str(migration_id), None
            )

    async def drive(
        self,
        *,
        evaluator: MigrationEvaluator | None = None,
        between: Callable[[], Awaitable[None]] | None = None,
    ) -> list[tuple[str, object]]:
        return await drive(self.ctx, self.queue, evaluator=evaluator or NO_EVAL, between=between)

    async def drive_one(self, *, evaluator: MigrationEvaluator | None = None) -> object:
        """只执行队列里最早投递的一个任务，返回它的结果。"""
        task = self.queue.sent.pop(0)
        return await run_task(self.ctx, task.name, task.args, evaluator or NO_EVAL)


# ---------------------------------------------------------------- 造数据


async def seed_served_library(
    factory: Factory, hub: FakeModelHub, *, documents: int = 2, chunks: int = 3, **kb: Any
) -> uuid.UUID:
    """服务空间为旧空间、向量齐全的知识库；目标空间的分区也先建好（发起时的 DDL 变成空操作）。"""
    async with factory() as session:
        base = await seed_kb(session, space_id=OLD_SPACE, **kb)
        for index in range(documents):
            document = await seed_document(session, base, name=f"手册{index}.txt")
            contents = [f"第{index}篇第{position}段：安装与配置" for position in range(chunks)]
            await seed_chunks(session, document, contents)
        await seed_vectors(session, kb_id=base.id, layout=layout_of(hub, OLD_SPACE), hub=hub)
        await ensure_space_partition(session, layout_of(hub, NEW_SPACE))
        await session.commit()
        return base.id


async def _write_spaces(
    session: AsyncSession,
    hub: FakeModelHub,
    kb_id: uuid.UUID,
    document_id: uuid.UUID,
    spaces: Sequence[int],
) -> None:
    for space_id in spaces:
        layout = layout_of(hub, space_id)
        pending = await missing_chunks(
            session, kb_id=kb_id, space_id=space_id, document_id=document_id, limit=_BATCH
        )
        items = [(chunk, hub.vector_for(space_id, chunk.text)) for chunk in pending]
        await write_vectors(session, kb_id=kb_id, layout=layout, items=items)


async def stage_document(
    session: AsyncSession,
    hub: FakeModelHub,
    kb_id: uuid.UUID,
    contents: Sequence[str],
    *,
    only_spaces: Sequence[int] | None = None,
) -> uuid.UUID:
    """模拟一次入库、不提交：共享锁住知识库行读写集合，插入就绪的文档和分块，给写集合里
    每个空间写向量。only_spaces 不为空时只写这些空间：模拟「分块在服务、某个空间却没写上」的缺口。
    """
    write_set = await lock_write_set(session, kb_id, mode="share")
    assert write_set is not None
    base = await session.get(KnowledgeBaseTable, kb_id)
    assert base is not None
    document = await seed_document(session, base, name=f"新文档{uuid.uuid4().hex[:8]}.txt")
    await seed_chunks(session, document, contents)
    spaces = only_spaces if only_spaces is not None else write_set
    await _write_spaces(session, hub, kb_id, document.id, spaces)
    return document.id


async def write_document(
    factory: Factory,
    hub: FakeModelHub,
    kb_id: uuid.UUID,
    contents: Sequence[str],
    *,
    only_spaces: Sequence[int] | None = None,
) -> uuid.UUID:
    """stage_document 并提交。"""
    async with factory() as session:
        document_id = await stage_document(session, hub, kb_id, contents, only_spaces=only_spaces)
        await session.commit()
        return document_id


async def _lock_document(session: AsyncSession, document_id: uuid.UUID) -> None:
    """文档级变更先排他锁住文档行（第 7 节）：和向量写入的「知识库共享 → 文档共享」不成环。"""
    stmt = select(DocumentTable.id).where(DocumentTable.id == document_id).with_for_update()
    await session.execute(stmt)


async def delete_document(factory: Factory, document_id: uuid.UUID) -> None:
    """模拟删除：先标成 deleting（不再算在服务），再删段落；分块和向量随外键级联删掉。"""
    async with factory() as session:
        await _lock_document(session, document_id)
        await session.execute(
            update(DocumentTable)
            .where(DocumentTable.id == document_id)
            .values(status=DocumentStatus.DELETING.value)
        )
        await session.commit()
    async with factory() as session:
        await _lock_document(session, document_id)
        await session.execute(
            delete(ParagraphTable).where(ParagraphTable.document_id == document_id)
        )
        await session.execute(delete(DocumentTable).where(DocumentTable.id == document_id))
        await session.commit()


# ---------------------------------------------------------------- 读状态


@dataclass(frozen=True)
class BaseState:
    space_id: int
    pending_space_id: int | None
    previous_space_id: int | None


async def base_state(factory: Factory, kb_id: uuid.UUID) -> BaseState:
    async with factory() as session:
        row = (
            await session.execute(
                select(
                    KnowledgeBaseTable.space_id,
                    KnowledgeBaseTable.pending_space_id,
                    KnowledgeBaseTable.previous_space_id,
                ).where(KnowledgeBaseTable.id == kb_id)
            )
        ).one()
    return BaseState(row.space_id, row.pending_space_id, row.previous_space_id)


async def set_migration(factory: Factory, migration_id: uuid.UUID, **values: object) -> None:
    """直接改迁移行的列：把 updated_at 拨回过去、伪造租约或状态，造出巡检要处理的情形。"""
    async with factory() as session:
        await session.execute(
            update(SpaceMigrationTable).where(SpaceMigrationTable.id == migration_id).values(values)
        )
        await session.commit()


async def load_migration(factory: Factory, migration_id: uuid.UUID) -> SpaceMigrationTable:
    async with factory() as session:
        migration = await session.get(SpaceMigrationTable, migration_id)
        assert migration is not None
        return migration


async def missing_in(factory: Factory, kb_id: uuid.UUID, space_id: int) -> int:
    """在服务的分块里，这个空间缺向量的条数。"""
    async with factory() as session:
        _, missing = await count_missing(session, kb_id, space_id)
    return missing


async def vector_count(factory: Factory, kb_id: uuid.UUID, space_id: int) -> int:
    async with factory() as session:
        stmt = select(func.count()).where(
            ChunkVectorTable.space_id == space_id, ChunkVectorTable.kb_id == kb_id
        )
        return int((await session.execute(stmt)).scalar_one())


async def chunk_ids(factory: Factory, document_id: uuid.UUID) -> list[uuid.UUID]:
    async with factory() as session:
        stmt = select(ChunkTable.id).where(ChunkTable.document_id == document_id)
        return list((await session.execute(stmt)).scalars())


# ---------------------------------------------------------------- 评测器与任务驱动


@dataclass(frozen=True)
class FakeReport:
    space_id: int
    recall_at_5: float = 0.8
    mrr: float = 0.7
    vector_recall_at_5: float = 0.6
    case_count: int = 4
    evaluated_count: int = 4

    def dump(self) -> dict[str, Any]:
        return {**asdict(self), "cases": []}


@dataclass
class FakeEvaluator:
    """固定的新旧两份报告；new_recall 控制新空间的 Recall@5。no_cases 为真时表示没有评测集。"""

    new_recall: float = 0.8
    no_cases: bool = False
    calls: list[EvalTarget] = field(default_factory=list)

    async def __call__(
        self, ctx: KnowledgeWorkerContext, eval_target: EvalTarget
    ) -> EvalComparison | None:
        self.calls.append(eval_target)
        if self.no_cases:
            return None
        old = FakeReport(space_id=eval_target.old_space_id)
        new = FakeReport(space_id=eval_target.new_space_id, recall_at_5=self.new_recall)
        return EvalComparison(old=old, new=new)


NO_EVAL = FakeEvaluator(no_cases=True)


async def run_task(
    ctx: KnowledgeWorkerContext, name: str, args: Sequence[str | int], evaluator: MigrationEvaluator
) -> object:
    if name == task_names.EMBED_BACKFILL_BATCH:
        migration_id = uuid.UUID(str(args[0]))
        return await backfill.run_backfill_batch(ctx, migration_id, retry_delays=NO_RETRY_DELAYS)
    if name == task_names.VERIFY_SPACE_MIGRATION:
        return await verify.run_verify(ctx, uuid.UUID(str(args[0])), evaluator=evaluator)
    if name == task_names.PURGE_SPACE_VECTORS:
        kb_id = uuid.UUID(str(args[0]))
        return await maintenance.purge_space_vectors(ctx, kb_id, int(args[1]))
    raise AssertionError(f"未知任务 {name}")


async def drive(
    ctx: KnowledgeWorkerContext,
    queue: RecordingTaskQueue,
    *,
    evaluator: MigrationEvaluator = NO_EVAL,
    max_steps: int = 100,
    between: Callable[[], Awaitable[None]] | None = None,
) -> list[tuple[str, object]]:
    """按投递顺序执行队列里的任务，直到队列为空；between 在每个任务之间执行（模拟并发写入）。"""
    trail: list[tuple[str, object]] = []
    for _ in range(max_steps):
        pending = queue.take()
        if not pending:
            return trail
        for task in pending:
            trail.append((task.name, await run_task(ctx, task.name, task.args, evaluator)))
            if between is not None:
                await between()
    raise AssertionError(f"{max_steps} 步之内没有跑完: {trail[-5:]}")
