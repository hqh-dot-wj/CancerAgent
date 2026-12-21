"""K3 路由测试的公共部分：挂命中测试、评测两个子路由的应用，造一个带语料、分好级别的库。

夹具（pg_session_factory、test_settings）由各测试文件自己声明，这里只放普通函数。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import httpx
from fastapi import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.iam.permissions import Level
from app.iam.ports import UserRecord
from app.knowledge.api import eval as eval_api
from app.knowledge.api import retrieval as retrieval_api
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app, create_user, grant_kb
from tests.helpers.knowledge_bases_support import kb_url
from tests.helpers.knowledge_retrieval_corpus import SeededDoc, corpus_hub, seed_corpus

type Factory = async_sessionmaker[AsyncSession]

RERANK_ROUTE = "@rerank"


def k3_router() -> APIRouter:
    """两个子路由合在一起，按生产前缀挂载（build_knowledge_app 的默认前缀）。"""
    router = APIRouter()
    router.include_router(retrieval_api.router)
    router.include_router(eval_api.router)
    return router


def build_k3_app(factory: Factory, settings: Settings) -> KnowledgeTestApp:
    configured = settings.model_copy(update={"knowledge_rerank_default_route": RERANK_ROUTE})
    return build_knowledge_app(k3_router(), factory, settings=configured, model_hub=corpus_hub(1))


@dataclass(frozen=True)
class Library:
    """owner 建的库，editor 有 edit，viewer 有 view。"""

    doc: SeededDoc
    owner: UserRecord
    editor: UserRecord
    viewer: UserRecord
    editor_client: httpx.AsyncClient
    viewer_client: httpx.AsyncClient

    @property
    def kb_id(self) -> uuid.UUID:
        return self.doc.kb_id

    def url(self, *parts: object) -> str:
        return kb_url(self.kb_id, *parts)


async def open_library(kapp: KnowledgeTestApp, *, name: str = "产品手册") -> Library:
    suffix = uuid.uuid4().hex[:8]
    owner = await create_user(kapp.factory, f"owner{suffix}")
    editor = await create_user(kapp.factory, f"editor{suffix}")
    viewer = await create_user(kapp.factory, f"viewer{suffix}")
    doc = await seed_corpus(kapp.factory, kapp.model_hub, owner_id=owner.id, name=name)
    await grant_kb(kapp.factory, str(doc.kb_id), editor, Level.EDIT)
    await grant_kb(kapp.factory, str(doc.kb_id), viewer, Level.VIEW)
    return Library(
        doc=doc,
        owner=owner,
        editor=editor,
        viewer=viewer,
        editor_client=await kapp.login(editor),
        viewer_client=await kapp.login(viewer),
    )
