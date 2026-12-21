"""检索与评测测试的语料（K3）：直接写表造库、文档、段落、分块和向量，不经过入库流水线。

每段内容用的字基本不重复：FakeModelHub 的向量按字的一元、二元组哈希，
问到哪一段，哪一段的距离就明显更近，名次可预期。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.knowledge.tables import KnowledgeBaseTable
from app.knowledge.vectors import SpaceLayout
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.knowledge_seed import seed_chunks, seed_document, seed_kb, seed_vectors

# 维度大一些，不相干的两段文字偶然靠近的概率就小
DIMS = 64
MANUAL = (
    "安装前先准备依赖环境",
    "配置网关的访问密钥",
    "升级之前备份数据库",
    "日志保留三十天后自动清理",
    "权限分为查看、使用、编辑和管理",
    "接口限流按每分钟请求数计算",
)

type Factory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class SeededDoc:
    kb_id: uuid.UUID
    document_id: uuid.UUID
    paragraph_ids: tuple[uuid.UUID, ...]
    chunk_ids: tuple[uuid.UUID, ...]


def corpus_hub(*space_ids: int) -> FakeModelHub:
    hub = FakeModelHub()
    for space_id in space_ids or (1,):
        hub.add_space(space_id, dims=DIMS, model_id=f"embed-{space_id}")
    return hub


def layout_of(hub: FakeModelHub, space_id: int) -> SpaceLayout:
    return SpaceLayout.from_space(hub.spaces[space_id])


async def _write_vectors(
    session: AsyncSession, hub: FakeModelHub, kb: KnowledgeBaseTable, spaces: Sequence[int]
) -> None:
    for space_id in spaces:
        await seed_vectors(session, kb_id=kb.id, layout=layout_of(hub, space_id), hub=hub)


async def add_document(
    factory: Factory,
    hub: FakeModelHub,
    kb_id: uuid.UUID,
    contents: Sequence[str] = MANUAL,
    *,
    vector_spaces: Sequence[int] | None = None,
    chunk_fields: dict[str, Any] | None = None,
    **document_fields: Any,
) -> SeededDoc:
    """给已有的库加一份文档；vector_spaces 默认是库的写集合（服务空间加迁移目标）。"""
    async with factory() as session:
        kb = await session.get(KnowledgeBaseTable, kb_id)
        assert kb is not None
        document = await seed_document(session, kb, **document_fields)
        chunks = await seed_chunks(session, document, contents, **(chunk_fields or {}))
        spaces = vector_spaces
        if spaces is None:
            spaces = [kb.space_id, *([kb.pending_space_id] if kb.pending_space_id else [])]
        await _write_vectors(session, hub, kb, spaces)
        await session.commit()
        return SeededDoc(
            kb_id=kb.id,
            document_id=document.id,
            paragraph_ids=tuple(chunk.paragraph_id for chunk in chunks),
            chunk_ids=tuple(chunk.id for chunk in chunks),
        )


async def seed_corpus(
    factory: Factory,
    hub: FakeModelHub,
    contents: Sequence[str] = MANUAL,
    **kb_fields: Any,
) -> SeededDoc:
    """新建一个库和一份文档；kb_fields 可以覆盖任意列（space_id、owner_id、status 等）。"""
    async with factory() as session:
        kb = await seed_kb(session, **kb_fields)
        await session.commit()
    return await add_document(factory, hub, kb.id, contents)
