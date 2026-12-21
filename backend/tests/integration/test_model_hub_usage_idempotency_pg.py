"""真实 PostgreSQL：带幂等键的计量只落一行，并发写同一个键也不报错；不带键的照常追加。"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.model_hub.domain import UsageLogRecord
from app.model_hub.repo import SqlAlchemyModelHubRepository
from app.model_hub.tables import ModelUsageLogTable

pytestmark = pytest.mark.integration

KEY = "doc_parse_job:6b86b273ff34fce19d6b804eff5a3f5747ada4eaa22f1d49c01e52ddb7875b4b"
CONCURRENT_WRITERS = 4


def _usage(key: str | None, *, pages: float = 3.0) -> UsageLogRecord:
    return UsageLogRecord(
        provider_id="prv_it",
        model_id="mdl_it",
        credential_id="cred_it",
        category="ocr_doc",
        billing_unit="pages",
        unit_quantity=pages,
        usage_metrics={"pages": pages},
        cost_cny=pages * 0.05,
        idempotency_key=key,
    )


async def _count(factory: async_sessionmaker[AsyncSession], key: str | None) -> int:
    column = ModelUsageLogTable.idempotency_key
    where = column.is_(None) if key is None else column == key
    async with factory() as session:
        return int(
            (
                await session.execute(
                    select(func.count()).select_from(ModelUsageLogTable).where(where)
                )
            ).scalar_one()
        )


async def test_same_key_is_recorded_once_and_unkeyed_rows_append(pg_engine: AsyncEngine) -> None:
    factory = async_sessionmaker(bind=pg_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        repo = SqlAlchemyModelHubRepository(session, session_factory=factory)
        await repo.record_usage(_usage(KEY))
        # 重放时页数即便不同也不覆盖第一次的记录
        await repo.record_usage(_usage(KEY, pages=9.0))
        await repo.record_usage(_usage(None))
        await repo.record_usage(_usage(None))
        await repo.record_usage(_usage(f"{KEY}-other"))

    assert await _count(factory, KEY) == 1
    assert await _count(factory, None) == 2
    assert await _count(factory, f"{KEY}-other") == 1
    async with factory() as session:
        row = (
            await session.execute(
                select(ModelUsageLogTable).where(ModelUsageLogTable.idempotency_key == KEY)
            )
        ).scalar_one()
    assert (row.unit_quantity, row.usage_metrics, row.billing_unit) == (
        3.0,
        {"pages": 3.0},
        "pages",
    )


async def test_concurrent_writers_with_same_key_leave_one_row(pg_engine: AsyncEngine) -> None:
    factory = async_sessionmaker(bind=pg_engine, class_=AsyncSession, expire_on_commit=False)

    async def _write() -> None:
        async with factory() as session:
            repo = SqlAlchemyModelHubRepository(session, session_factory=factory)
            await repo.record_usage(_usage(KEY))

    await asyncio.gather(*(_write() for _ in range(CONCURRENT_WRITERS)))
    assert await _count(factory, KEY) == 1
