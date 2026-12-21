"""骨架（真实 PostgreSQL + pgvector）：向量分区、写入与缺失查询、写集合、启停、检索表达式走索引、
术语前缀树加载、知识库资源解析器。"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import Select, Text, bindparam, select, text, update
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.knowledge.enums import DocumentStatus, KnowledgeBaseStatus
from app.knowledge.resources import KnowledgeBaseResolver
from app.knowledge.tables import ChunkTable, ChunkVectorTable, KnowledgeBaseTable, TermTable
from app.knowledge.text import TermTrieCache, build_tsquery, term_trie_for
from app.knowledge.vectors import (
    ChunkToEmbed,
    SpaceLayout,
    cosine_distance,
    delete_space_vectors,
    ensure_space_partition,
    missing_chunks,
    set_document_vectors_enabled,
    vector_literal,
    write_vectors,
)
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.knowledge_seed import seed_chunks, seed_document, seed_kb, seed_vectors

pytestmark = pytest.mark.integration

DIMS = 8
CONTENTS = ("安装前先准备依赖", "配置网关的访问密钥", "常见问题与排查")

type Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
def hub() -> FakeModelHub:
    fake = FakeModelHub()
    fake.add_space(1, dims=DIMS)
    fake.add_space(2, dims=DIMS, model_id="embed-new")
    return fake


def layout_of(hub: FakeModelHub, space_id: int) -> SpaceLayout:
    return SpaceLayout.from_space(hub.spaces[space_id])


async def seed_library(factory: Factory, **kb_fields: object) -> tuple[uuid.UUID, uuid.UUID]:
    async with factory() as session:
        kb = await seed_kb(session, **kb_fields)
        document = await seed_document(session, kb)
        await seed_chunks(session, document, CONTENTS)
        await session.commit()
        return kb.id, document.id


async def vector_rows(factory: Factory, space_id: int) -> list[tuple[uuid.UUID, bool]]:
    async with factory() as session:
        stmt = select(ChunkVectorTable.chunk_id, ChunkVectorTable.enabled).where(
            ChunkVectorTable.space_id == space_id
        )
        return [(row.chunk_id, row.enabled) for row in (await session.execute(stmt)).all()]


async def test_ensure_partition_is_idempotent_and_restores_lock_timeout(
    pg_session_factory: Factory, hub: FakeModelHub
) -> None:
    layout = layout_of(hub, 1)
    async with pg_session_factory() as session:
        await session.execute(text("SET LOCAL lock_timeout = '7s'"))
        await ensure_space_partition(session, layout)
        await ensure_space_partition(session, layout)
        timeout = (await session.execute(text("SELECT current_setting('lock_timeout')"))).scalar()
        await session.commit()
    assert timeout == "7s"
    async with pg_session_factory() as session:
        indexes = dict(
            (
                await session.execute(
                    text(
                        "SELECT indexname, indexdef FROM pg_indexes "
                        "WHERE tablename = 'kb_chunk_vector_s1'"
                    )
                )
            ).all()
        )
    assert "embedding)::vector(8)) vector_cosine_ops" in indexes["kb_chunk_vector_s1_hnsw"]
    assert "(kb_id, document_id)" in indexes["kb_chunk_vector_s1_kb_doc"]


async def test_missing_chunks_and_write_vectors_roundtrip(
    pg_session_factory: Factory, hub: FakeModelHub
) -> None:
    kb_id, document_id = await seed_library(pg_session_factory)
    layout = layout_of(hub, 1)
    async with pg_session_factory() as session:
        await ensure_space_partition(session, layout)
        pending = await missing_chunks(session, kb_id=kb_id, space_id=1, limit=10)
        assert [chunk.chunk_id for chunk in pending] == sorted(chunk.chunk_id for chunk in pending)
        assert {chunk.text for chunk in pending} == {f"手册\n{content}" for content in CONTENTS}
        first_page = await missing_chunks(session, kb_id=kb_id, space_id=1, limit=2)
        rest = await missing_chunks(
            session, kb_id=kb_id, space_id=1, after_id=first_page[-1].chunk_id, limit=10
        )
        assert first_page + rest == pending
        assert (
            await missing_chunks(
                session, kb_id=kb_id, space_id=1, document_id=document_id, doc_version=2, limit=10
            )
            == []
        )
        items = [(chunk, hub.vector_for(1, chunk.text)) for chunk in pending]
        assert await write_vectors(session, kb_id=kb_id, layout=layout, items=items) == len(items)
        await session.commit()
    async with pg_session_factory() as session:
        assert await missing_chunks(session, kb_id=kb_id, space_id=1, limit=10) == []
        # 分块内容变了（content_sha 不同）：旧向量不算数，旧 sha 的写入被跳过
        changed = pending[0]
        await session.execute(
            update(ChunkTable).where(ChunkTable.id == changed.chunk_id).values(content_sha="x" * 64)
        )
        again = await missing_chunks(session, kb_id=kb_id, space_id=1, limit=10)
        assert [chunk.chunk_id for chunk in again] == [changed.chunk_id]
        stale = [(changed, hub.vector_for(1, changed.text))]
        assert await write_vectors(session, kb_id=kb_id, layout=layout, items=stale) == 0


async def test_missing_chunks_serving_only_skips_unserved_versions(
    pg_session_factory: Factory,
) -> None:
    async with pg_session_factory() as session:
        kb = await seed_kb(session)
        ready = await seed_document(session, kb, name="在服务.txt")
        never_ready = await seed_document(
            session, kb, name="首次失败.txt", status=DocumentStatus.FAILED, active_version=None
        )
        deleting = await seed_document(
            session, kb, name="删除中.txt", status=DocumentStatus.DELETING
        )
        served = await seed_chunks(session, ready, ["旧版本正文"])
        await seed_chunks(session, ready, ["重建中的新版本"], doc_version=2)
        await seed_chunks(session, never_ready, ["没有可服务的版本"], doc_version=1)
        await seed_chunks(session, deleting, ["要删的正文"])
        await session.commit()
    async with pg_session_factory() as session:
        everything = await missing_chunks(session, kb_id=kb.id, space_id=1, limit=10)
        serving = await missing_chunks(
            session, kb_id=kb.id, space_id=1, serving_only=True, limit=10
        )
    assert len(everything) == 4
    assert [chunk.chunk_id for chunk in serving] == [chunk.id for chunk in served]


async def test_write_vectors_rejects_wrong_dims(
    pg_session_factory: Factory, hub: FakeModelHub
) -> None:
    kb_id, document_id = await seed_library(pg_session_factory)
    chunk = ChunkToEmbed(uuid.uuid4(), document_id, "0" * 64, "x")
    async with pg_session_factory() as session:
        with pytest.raises(ValueError, match="维度"):
            await write_vectors(
                session, kb_id=kb_id, layout=layout_of(hub, 1), items=[(chunk, (0.1, 0.2))]
            )


async def test_write_set_gates_writes_and_deletes(
    pg_session_factory: Factory, hub: FakeModelHub
) -> None:
    kb_id, _ = await seed_library(pg_session_factory)
    async with pg_session_factory() as session:
        await ensure_space_partition(session, layout_of(hub, 2))
        # 空间 2 不在写集合里：什么都不写
        assert await seed_vectors(session, kb_id=kb_id, layout=layout_of(hub, 2), hub=hub) == 0
        await session.execute(
            update(KnowledgeBaseTable)
            .where(KnowledgeBaseTable.id == kb_id)
            .values(pending_space_id=2)
        )
        written = await seed_vectors(session, kb_id=kb_id, layout=layout_of(hub, 2), hub=hub)
        assert written == len(CONTENTS)
        # 还在写集合里的空间拒绝删除
        assert await delete_space_vectors(session, kb_id=kb_id, space_id=2, limit=2) == 0
        await session.execute(
            update(KnowledgeBaseTable)
            .where(KnowledgeBaseTable.id == kb_id)
            .values(pending_space_id=None)
        )
        assert await delete_space_vectors(session, kb_id=kb_id, space_id=2, limit=2) == 2
        assert await delete_space_vectors(session, kb_id=kb_id, space_id=2, limit=2) == 1
        assert await delete_space_vectors(session, kb_id=kb_id, space_id=2, limit=2) == 0
        await session.commit()


async def test_set_document_vectors_enabled_covers_all_partitions(
    pg_session_factory: Factory, hub: FakeModelHub
) -> None:
    kb_id, document_id = await seed_library(pg_session_factory, pending_space_id=2)
    async with pg_session_factory() as session:
        for space_id in (1, 2):
            await seed_vectors(session, kb_id=kb_id, layout=layout_of(hub, space_id), hub=hub)
        await set_document_vectors_enabled(
            session, document_id=document_id, doc_version=1, enabled=False
        )
        await session.commit()
    for space_id in (1, 2):
        rows = await vector_rows(pg_session_factory, space_id)
        assert len(rows) == len(CONTENTS)
        assert not any(enabled for _, enabled in rows)
    async with pg_session_factory() as session:
        flags = (await session.execute(select(ChunkTable.enabled))).scalars().all()
    assert flags and not any(flags)


async def test_query_expressions_hit_hnsw_and_gin_indexes(
    pg_session_factory: Factory, hub: FakeModelHub
) -> None:
    kb_id, _ = await seed_library(pg_session_factory)
    layout = layout_of(hub, 1)
    async with pg_session_factory() as session:
        await seed_vectors(session, kb_id=kb_id, layout=layout, hub=hub)
        await session.commit()
    vec = ChunkVectorTable
    dist = cosine_distance(layout, vec.embedding, "q")
    vector_stmt = (
        select(vec.chunk_id, dist.label("dist"))
        .where(vec.space_id == 1, vec.kb_id == bindparam("kb"), vec.enabled)
        .order_by(dist)
        .limit(3)
    )
    keyword_stmt = select(ChunkTable.content).where(
        ChunkTable.kb_id == bindparam("kb"),
        ChunkTable.enabled,
        ChunkTable.tsv.bool_op("@@")(sql_cast(bindparam("tsq", type_=Text), TSQUERY)),
    )
    query = vector_literal(hub.vector_for(1, f"手册\n{CONTENTS[1]}"))
    params = {"kb": kb_id, "q": query, "tsq": build_tsquery("网关密钥怎么配置")}
    async with pg_session_factory() as session:
        nearest = (await session.execute(vector_stmt, params)).all()
        matched = (await session.execute(keyword_stmt, params)).scalars().all()
    assert nearest[0].dist == pytest.approx(0.0, abs=1e-6)
    assert matched == [CONTENTS[1]]
    # 表很小时规划器本来就会顺序扫描：关掉别的路，只验证表达式能匹配上索引
    vector_explain = await explain(
        pg_session_factory, vector_stmt, params, "enable_seqscan", "enable_sort"
    )
    # 分块表上按 kb_id 的 btree 索引也能用：在事务里临时删掉它们，结束时回滚恢复
    keyword_explain = await explain(
        pg_session_factory,
        keyword_stmt,
        params,
        "enable_seqscan",
        drop=("ix_kb_chunk_kb_id_id", "ix_kb_chunk_doc_version"),
    )
    assert "kb_chunk_vector_s1_hnsw" in vector_explain
    assert "ix_kb_chunk_kb_tsv" in keyword_explain


async def explain(
    factory: Factory,
    stmt: Select[Any],
    params: dict[str, object],
    *off: str,
    drop: tuple[str, ...] = (),
) -> str:
    """在驱动层执行 EXPLAIN：编译出的语句带着自己的内部参数（LIMIT 等），一并传进去。

    off 是要关掉的规划器开关，drop 是要临时删掉的索引；会话不提交，结束时一起回滚。
    """
    async with factory() as session:
        for setting in off:
            await session.execute(text(f"SET LOCAL {setting} = off"))
        for index in drop:
            await session.execute(text(f"DROP INDEX {index}"))
        compiled = stmt.compile(dialect=session.get_bind().dialect)
        conn = await session.connection()
        result = await conn.exec_driver_sql(f"EXPLAIN {compiled}", {**compiled.params, **params})
        return "\n".join(str(row[0]) for row in result.all())


async def test_term_trie_for_loads_terms_and_caches_by_version(
    pg_session_factory: Factory,
) -> None:
    async with pg_session_factory() as session:
        kb = await seed_kb(session, term_version=3)
        empty = await seed_kb(session, name="空库")
        session.add_all(
            TermTable(kb_id=kb.id, term=term, created_by="u") for term in ("大模型网关", "rag")
        )
        await session.commit()
    cache = TermTrieCache()
    async with pg_session_factory() as session:
        trie = await term_trie_for(session, {kb.id: 3, empty.id: 0}, cache=cache)
    assert trie.terms == frozenset({"大模型网关", "rag"})
    assert cache.lookup((kb.id, 3)) is not None
    assert cache.lookup((empty.id, 0)) is not None


async def test_resolver_hides_deleting_and_transfers_owner(pg_session_factory: Factory) -> None:
    async with pg_session_factory() as session:
        active = await seed_kb(session, owner_id="u_a", name="甲库")
        deleting = await seed_kb(
            session, owner_id="u_a", name="乙库", status=KnowledgeBaseStatus.DELETING.value
        )
        await session.commit()
    async with pg_session_factory() as session:
        resolver = KnowledgeBaseResolver(session)
        ref = await resolver.get_resource(str(active.id))
        assert ref is not None and (ref.owner_id, ref.name) == ("u_a", "甲库")
        assert await resolver.get_resource(str(deleting.id)) is None
        assert await resolver.get_resource("not-a-uuid") is None
        assert await resolver.count_owned("u_a") == 1
        moved = await resolver.transfer_all_owned("u_a", "u_b")
        assert set(moved) == {str(active.id), str(deleting.id)}
        await resolver.transfer_owner(str(active.id), "u_c")
        await session.commit()
    async with pg_session_factory() as session:
        stmt = select(KnowledgeBaseTable.name, KnowledgeBaseTable.owner_id)
        owners = dict((await session.execute(stmt)).all())
        version = (
            await session.execute(
                select(KnowledgeBaseTable.version).where(KnowledgeBaseTable.id == active.id)
            )
        ).scalar_one()
    assert owners == {"甲库": "u_c", "乙库": "u_b"}
    assert version == 3
