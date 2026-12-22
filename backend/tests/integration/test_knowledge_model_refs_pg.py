"""知识库对模型、路由、向量空间的引用（真实 PostgreSQL，model-hub-v2.md 第 6.8 节）。

库上的空间与模型字段、retrieval_defaults 里的查询改写模型、进行中的换模型、三个默认路由配置；
已结束的换模型不算引用；describe 按库 id 给库名。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge.enums import MigrationStatus
from app.knowledge.model_refs import KnowledgeModelReferences
from app.knowledge.tables import KnowledgeBaseTable, SpaceMigrationTable
from app.model_hub.service import ExternalReference, ReferenceKind, ReferenceQuery
from tests.helpers.knowledge_seed import SEED_OWNER_ID, seed_kb

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

KB = ReferenceKind.KNOWLEDGE_BASE.value


@dataclass(frozen=True)
class Seeded:
    manual: str
    policy: str
    open_migration: str


def _migration(
    kb: KnowledgeBaseTable, pair: tuple[int, int], status: MigrationStatus
) -> SpaceMigrationTable:
    return SpaceMigrationTable(
        id=uuid.uuid4(),
        kb_id=kb.id,
        from_space_id=pair[0],
        to_space_id=pair[1],
        status=status.value,
        created_by=SEED_OWNER_ID,
    )


async def _seed(factory: Factory) -> Seeded:
    async with factory() as session:
        manual = await seed_kb(
            session,
            name="产品手册",
            space_id=1,
            previous_space_id=2,
            ocr_model_or_route="ocr-model",
            rerank_model_or_route="@rerank",
            query_model_or_route="chat-mini",
        )
        policy = await seed_kb(
            session, name="制度库", space_id=3, pending_space_id=4, figure_model_or_route="vl"
        )
        backfilling = _migration(policy, (3, 4), MigrationStatus.BACKFILLING)
        session.add(backfilling)
        session.add(_migration(manual, (5, 1), MigrationStatus.RETIRED))  # 已结束：不算
        await session.commit()
        return Seeded(str(manual.id), str(policy.id), str(backfilling.id))


def _provider(settings: Settings) -> Callable[[], Settings]:
    configured = settings.model_copy(
        update={
            "knowledge_rerank_default_route": "@rerank",
            "knowledge_ocr_default_route": "ocr-other",
        }
    )
    return lambda: configured


def _keys(refs: list[ExternalReference]) -> set[tuple[str, str, str, str, str]]:
    return {(ref.kind.value, ref.id, ref.label, ref.field, ref.target) for ref in refs}


async def test_finds_kb_fields_open_migrations_and_config(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    seeded = await _seed(pg_session_factory)
    source = KnowledgeModelReferences(_provider(test_settings))
    query = ReferenceQuery(
        model_ids=("ocr-model", "chat-mini", "vl", "unused"),
        route_aliases=("@rerank",),
        space_ids=(1, 2, 4, 5),
    )
    async with pg_session_factory() as session:
        refs = await source.find_references(session, query)

    m, p = seeded.manual, seeded.policy
    rerank_env = "KNOWLEDGE_RERANK_DEFAULT_ROUTE"
    assert _keys(refs) == {
        (KB, m, "产品手册", "space_id", "1"),
        (KB, m, "产品手册", "previous_space_id", "2"),
        (KB, m, "产品手册", "ocr_model_or_route", "ocr-model"),
        (KB, m, "产品手册", "rerank_model_or_route", "@rerank"),
        (KB, m, "产品手册", "query_model_or_route", "chat-mini"),
        (KB, p, "制度库", "pending_space_id", "4"),
        (KB, p, "制度库", "figure_model_or_route", "vl"),
        ("space_migration", seeded.open_migration, "制度库", "to_space_id", "4"),
        ("config", rerank_env, "知识库默认重排模型", rerank_env, "@rerank"),
    }


async def test_queries_one_kind_at_a_time(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    seeded = await _seed(pg_session_factory)
    source = KnowledgeModelReferences(_provider(test_settings))
    async with pg_session_factory() as session:
        by_space = await source.find_references(session, ReferenceQuery(space_ids=(2,)))
        by_model = await source.find_references(session, ReferenceQuery(model_ids=("ocr-other",)))
        nothing = await source.find_references(session, ReferenceQuery())
    assert _keys(by_space) == {(KB, seeded.manual, "产品手册", "previous_space_id", "2")}
    assert [(ref.kind, ref.id) for ref in by_model] == [
        (ReferenceKind.CONFIG, "KNOWLEDGE_OCR_DEFAULT_ROUTE")
    ]
    assert nothing == []


async def test_describe_names_kbs(pg_session_factory: Factory) -> None:
    seeded = await _seed(pg_session_factory)
    source = KnowledgeModelReferences(lambda: None)
    unknown = "00000000-0000-0000-0000-000000000009"
    async with pg_session_factory() as session:
        names = await source.describe(
            session, "kb", [seeded.manual, seeded.policy, "not-a-uuid", unknown]
        )
        other = await source.describe(session, "agent", [seeded.manual])
    assert names == {seeded.manual: "产品手册", seeded.policy: "制度库"}
    assert other == {}
