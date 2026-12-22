"""运行时上报待优化问题 report_missed_query（真实 PostgreSQL，agent-v1.md 第 15.1 节第 3 步）。

- 一次报多个知识库只发一条语句；每个 active 的库各一条，source 为 runtime；删除中的库跳过。
- 同库同规范化查询词处于 open 时累加次数，更新原文、命中数、最高分；source 保持首次登记的值。
- 已处理的不累加，另起一条 open；去掉空白后为空、没有库时什么都不写；不提交，由调用方提交。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.knowledge.enums import KnowledgeBaseStatus, MissedQuerySource, MissedQueryStatus
from app.knowledge.retrieval import report_missed_query
from app.knowledge.tables import MissedQueryTable
from app.knowledge.text import fold
from tests.helpers.knowledge_seed import seed_kb

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

QUERY = "  重置 VPN 密码 "
# 全角空格、全角字母、大小写不同，规范化后是同一个问题
SAME_QUERY = "重置\u3000ｖｐｎ　密码"
QUERY_LIMIT = 500
LONG_QUERY_REPEAT = 600
TOP_SCORE = 0.31
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


@contextmanager
def recorded_statements(engine: AsyncEngine) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


async def _bases(factory: Factory) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    async with factory() as session:
        first = await seed_kb(session, name="手册")
        second = await seed_kb(session, name="制度")
        deleting = await seed_kb(session, name="删除中", status=KnowledgeBaseStatus.DELETING.value)
        await session.commit()
    return first.id, second.id, deleting.id


async def _rows(factory: Factory) -> list[MissedQueryTable]:
    async with factory() as session:
        stmt = select(MissedQueryTable).order_by(
            MissedQueryTable.kb_id, MissedQueryTable.created_at
        )
        return list((await session.execute(stmt)).scalars())


async def _report(factory: Factory, kb_ids: list[uuid.UUID], query: str, **kwargs: Any) -> None:
    async with factory() as session:
        await report_missed_query(session, kb_ids=kb_ids, query=query, **kwargs)
        await session.commit()


async def test_one_statement_for_all_bases(
    pg_session_factory: Factory, pg_engine: AsyncEngine
) -> None:
    first, second, deleting = await _bases(pg_session_factory)

    async with pg_session_factory() as session:
        with recorded_statements(pg_engine) as statements:
            await report_missed_query(session, kb_ids=[first, second, deleting, first], query=QUERY)
        await session.commit()

    assert len(statements) == 1
    rows = await _rows(pg_session_factory)
    assert {row.kb_id for row in rows} == {first, second}
    for row in rows:
        assert (row.query_text, row.query_norm) == ("重置 VPN 密码", fold("重置 VPN 密码"))
        assert (row.source, row.status) == ("runtime", "open")
        assert (row.hit_count, row.top_score, row.occurrences) == (0, None, 1)


async def test_same_open_question_accumulates(pg_session_factory: Factory) -> None:
    first, second, _ = await _bases(pg_session_factory)
    async with pg_session_factory() as session:
        # 命中测试先登记过：累加时 source 不变
        session.add(
            MissedQueryTable(
                kb_id=second,
                query_norm=fold(QUERY),
                query_text="重置 VPN 密码",
                source=MissedQuerySource.HIT_TEST.value,
                hit_count=0,
                last_seen_at=EPOCH,
            )
        )
        await session.commit()

    await _report(pg_session_factory, [first, second], QUERY)
    await _report(pg_session_factory, [first, second], SAME_QUERY, hit_count=2, top_score=TOP_SCORE)

    rows = {row.kb_id: row for row in await _rows(pg_session_factory)}
    assert rows[first].occurrences == 2
    assert rows[second].occurrences == 3
    assert rows[second].source == MissedQuerySource.HIT_TEST.value
    for row in rows.values():
        assert row.query_text == SAME_QUERY.strip()
        assert (row.hit_count, row.top_score) == (2, TOP_SCORE)
        assert row.last_seen_at > EPOCH


async def test_resolved_question_starts_a_new_row(pg_session_factory: Factory) -> None:
    first, _, _ = await _bases(pg_session_factory)
    await _report(pg_session_factory, [first], QUERY)
    async with pg_session_factory() as session:
        row = (await session.execute(select(MissedQueryTable))).scalar_one()
        row.status = MissedQueryStatus.RESOLVED.value
        await session.commit()

    await _report(pg_session_factory, [first], QUERY)
    statuses = sorted((row.status, row.occurrences) for row in await _rows(pg_session_factory))
    assert statuses == [("open", 1), ("resolved", 1)]


async def test_nothing_written_without_query_or_bases(
    pg_session_factory: Factory, pg_engine: AsyncEngine
) -> None:
    first, _, _ = await _bases(pg_session_factory)
    async with pg_session_factory() as session:
        with recorded_statements(pg_engine) as statements:
            await report_missed_query(session, kb_ids=[first], query=" \n\t ")
            await report_missed_query(session, kb_ids=[], query=QUERY)
    assert statements == []

    # 调用方不提交时不落库
    async with pg_session_factory() as session:
        await report_missed_query(session, kb_ids=[first], query=QUERY)
        await session.rollback()
    assert await _rows(pg_session_factory) == []


async def test_long_query_is_truncated(pg_session_factory: Factory) -> None:
    first, _, _ = await _bases(pg_session_factory)
    await _report(pg_session_factory, [first], "问" * LONG_QUERY_REPEAT)
    (row,) = await _rows(pg_session_factory)
    assert (len(row.query_text), len(row.query_norm)) == (QUERY_LIMIT, QUERY_LIMIT)
