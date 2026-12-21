"""K2b 路由测试的公共部分：挂知识库、文档、术语三个子路由的应用，拼 URL，读审计行和知识库行。

夹具（pg_session_factory、test_settings）由各测试文件自己声明，这里只放普通函数。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.iam.permissions import Level
from app.iam.ports import UserRecord
from app.knowledge.api import bases, documents, terms
from app.knowledge.api.bases import COLLECTION_PATH
from app.knowledge.router import KNOWLEDGE_API_PREFIX
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app, grant_kb
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.knowledge_seed import seed_kb

type Factory = async_sessionmaker[AsyncSession]

KB_COLLECTION_URL = KNOWLEDGE_API_PREFIX + COLLECTION_PATH
SPACE_ID = 1
SPACE_DIMS = 8


def kb_url(kb_id: object, *parts: object) -> str:
    return "/".join([KNOWLEDGE_API_PREFIX, str(kb_id), *(str(part) for part in parts)])


def k2b_router() -> APIRouter:
    """知识库、文档、术语三个子路由，已带生产前缀；挂到应用上时不要再加前缀。

    include 时给 prefix：集合路由的路径不管是 "/" 还是 ""，都能挂上。
    """
    router = APIRouter()
    for module in (bases, documents, terms):
        router.include_router(module.router, prefix=KNOWLEDGE_API_PREFIX)
    return router


def build_k2b_app(factory: Factory, settings: Settings) -> KnowledgeTestApp:
    hub = FakeModelHub()
    hub.add_space(SPACE_ID, dims=SPACE_DIMS)
    return build_knowledge_app(k2b_router(), factory, settings=settings, prefix="", model_hub=hub)


async def make_kb(
    factory: Factory,
    owner: UserRecord,
    *,
    viewers: tuple[tuple[UserRecord, Level], ...] = (),
    **fields: Any,
) -> uuid.UUID:
    """直接写表造一个知识库（不经接口），viewers 里的人按给定级别授权。"""
    async with factory() as session:
        kb = await seed_kb(session, owner_id=owner.id, **fields)
        await session.commit()
    for user, level in viewers:
        await grant_kb(factory, str(kb.id), user, level)
    return kb.id


async def audit_rows(factory: Factory, action: str) -> list[AuditLogTable]:
    async with factory() as session:
        stmt = select(AuditLogTable).where(AuditLogTable.action == action)
        return list((await session.execute(stmt.order_by(AuditLogTable.at))).scalars().all())


async def load_kb(factory: Factory, kb_id: uuid.UUID) -> KnowledgeBaseTable | None:
    async with factory() as session:
        return await session.get(KnowledgeBaseTable, kb_id)


async def load_document(factory: Factory, document_id: uuid.UUID | str) -> DocumentTable | None:
    async with factory() as session:
        return await session.get(DocumentTable, uuid.UUID(str(document_id)))
