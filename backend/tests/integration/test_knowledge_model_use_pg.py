"""知识库与模型使用权（真实 PostgreSQL + SQL 版 IAM，agent-v1.md 第 18.4、18.6 节）。

- 列表带 action=use 只留能用的：所有者、被授了「使用」及以上；只能查看的不列。
- 新建知识库（向量空间的模型、选的模型）、改库上的模型、发起换模型：所选模型或路由要有「使用」，
  否则 403 PERMISSION_DENIED、什么都不写，并记一条资源列是模型的拒绝审计。
- 没在请求里改动的模型不查；清空不查；模型中心里查不到的目标不在这里拦。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus

import httpx
import pytest
from fastapi import APIRouter
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.iam.permissions import Level, Subject, SubjectType
from app.knowledge.api import bases, spaces
from app.knowledge.router import KNOWLEDGE_API_PREFIX
from app.knowledge.tables import KnowledgeBaseTable, SpaceMigrationTable
from app.model_hub.domain import ModelCategory
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app, create_user
from tests.helpers.knowledge_bases_support import (
    KB_COLLECTION_URL,
    audit_rows,
    kb_url,
    load_kb,
    make_kb,
)
from tests.helpers.knowledge_spaces_support import (
    DIMS,
    NEW_SPACE,
    OLD_SPACE,
    OTHER_SPACE,
    seed_served_library,
    spaces_hub,
)
from tests.helpers.model_hub_seed import (
    grant_use,
    revoke_everyone,
    seed_model,
    seed_provider,
    seed_route,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

UNKNOWN_SPACE = 99


@dataclass(frozen=True)
class Models:
    embed_ok: str
    embed_revoked: str
    ocr_revoked: str
    rerank_revoked: str


def _router() -> APIRouter:
    router = APIRouter()
    for module in (bases, spaces):
        router.include_router(module.router, prefix=KNOWLEDGE_API_PREFIX)
    return router


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    harness = build_knowledge_app(
        _router(), pg_session_factory, settings=test_settings, prefix="", model_hub=spaces_hub()
    )
    try:
        yield harness
    finally:
        await harness.aclose()


@pytest.fixture
async def models(kapp: KnowledgeTestApp) -> Models:
    """旧空间、另一个空间用可用的向量模型，新空间用收回了授权的；还有一个可用的路由 @ocr。"""
    async with kapp.factory() as session:
        provider_id = await seed_provider(session)
        embed_ok = await seed_model(session, provider_id, "向量", category=ModelCategory.EMBEDDING)
        embed_revoked = await seed_model(
            session, provider_id, "向量-收回", category=ModelCategory.EMBEDDING
        )
        ocr = await seed_model(session, provider_id, "识别", category=ModelCategory.OCR_DOC)
        ocr_revoked = await seed_model(
            session, provider_id, "识别-收回", category=ModelCategory.OCR_DOC
        )
        rerank_revoked = await seed_model(
            session, provider_id, "重排-收回", category=ModelCategory.RERANK
        )
        await seed_route(session, "@ocr", ocr, category=ModelCategory.OCR_DOC)
        for resource_id in (embed_revoked, ocr_revoked, rerank_revoked):
            await revoke_everyone(session, resource_id)
        await session.commit()
    for space_id, model_id in (
        (OLD_SPACE, embed_ok),
        (NEW_SPACE, embed_revoked),
        (OTHER_SPACE, embed_ok),
    ):
        kapp.model_hub.add_space(space_id, dims=DIMS, model_id=model_id)
    return Models(embed_ok, embed_revoked, ocr_revoked, rerank_revoked)


async def _kb_count(factory: Factory) -> int:
    async with factory() as session:
        return int((await session.execute(select(func.count(KnowledgeBaseTable.id)))).scalar_one())


async def _migration_count(factory: Factory) -> int:
    async with factory() as session:
        stmt = select(func.count(SpaceMigrationTable.id))
        return int((await session.execute(stmt)).scalar_one())


def _assert_denied(response: httpx.Response) -> None:
    assert response.status_code == HTTPStatus.FORBIDDEN, response.text
    assert response.json()["code"] == "PERMISSION_DENIED"


async def _list_ids(client: httpx.AsyncClient, **params: str) -> set[str]:
    response = await client.get(KB_COLLECTION_URL, params=params)
    assert response.status_code == HTTPStatus.OK, response.text
    return {item["id"] for item in response.json()["items"]}


@pytest.mark.security
async def test_use_list_only_shows_usable_bases(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    viewer = await create_user(kapp.factory, "viewer")
    auditor = await create_user(kapp.factory, "auditor", permissions={"knowledge.read_any"})
    own = await make_kb(kapp.factory, viewer, name="自己的")
    viewed = await make_kb(kapp.factory, owner, name="只能看", viewers=((viewer, Level.VIEW),))
    used = await make_kb(kapp.factory, owner, name="能用", viewers=((viewer, Level.USE),))

    client = await kapp.login(viewer)
    assert await _list_ids(client) == {str(own), str(viewed), str(used)}
    assert await _list_ids(client, action="use") == {str(own), str(used)}
    # 查看全部内容的权限码只给「查看」，不给「使用」
    auditor_client = await kapp.login(auditor)
    assert await _list_ids(auditor_client) == {str(own), str(viewed), str(used)}
    assert await _list_ids(auditor_client, action="use") == set()
    wrong = await client.get(KB_COLLECTION_URL, params={"action": "edit"})
    assert wrong.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


@pytest.mark.security
async def test_create_needs_use_on_space_and_selected_models(
    kapp: KnowledgeTestApp, models: Models
) -> None:
    creator = await create_user(kapp.factory, "creator", permissions={"knowledge.create"})
    client = await kapp.login(creator)

    _assert_denied(await client.post(KB_COLLECTION_URL, json={"name": "库", "space_id": NEW_SPACE}))
    rerank = {"name": "库", "space_id": OLD_SPACE, "rerank_model_or_route": models.rerank_revoked}
    _assert_denied(await client.post(KB_COLLECTION_URL, json=rerank))
    assert await _kb_count(kapp.factory) == 0
    denied = await audit_rows(kapp.factory, "authz.denied")
    assert [(row.resource_type, row.resource_id) for row in denied] == [
        ("model", models.embed_revoked),
        ("model", models.rerank_revoked),
    ]
    assert denied[1].summary["targets"] == [models.rerank_revoked]

    # 可用的路由放行；模型中心里查不到的目标不在这里拦
    ok = {
        "name": "可用",
        "space_id": OLD_SPACE,
        "ocr_model_or_route": "@ocr",
        "query_model_or_route": "not-in-model-hub",
    }
    created = await client.post(KB_COLLECTION_URL, json=ok)
    assert created.status_code == HTTPStatus.CREATED, created.text

    async with kapp.factory() as session:
        await grant_use(session, models.rerank_revoked, Subject(SubjectType.USER, creator.id))
        await session.commit()
    regranted = await client.post(KB_COLLECTION_URL, json={**rerank, "name": "授权后"})
    assert regranted.status_code == HTTPStatus.CREATED, regranted.text
    assert await _kb_count(kapp.factory) == 2


@pytest.mark.security
async def test_update_checks_only_changed_models(kapp: KnowledgeTestApp, models: Models) -> None:
    owner = await create_user(kapp.factory, "owner")
    kb_id = await make_kb(kapp.factory, owner, rerank_model_or_route=models.rerank_revoked)
    client = await kapp.login(owner)

    renamed = await client.patch(kb_url(kb_id), json={"name": "改名"})
    assert renamed.status_code == HTTPStatus.OK, renamed.text
    _assert_denied(
        await client.patch(kb_url(kb_id), json={"ocr_model_or_route": models.ocr_revoked})
    )
    _assert_denied(
        await client.patch(
            kb_url(kb_id),
            json={"name": "又改名", "query_model_or_route": models.embed_revoked},
        )
    )
    kb = await load_kb(kapp.factory, kb_id)
    assert kb is not None
    assert (kb.name, kb.ocr_model_or_route, kb.query_model_or_route) == ("改名", None, None)

    cleared = await client.patch(kb_url(kb_id), json={"rerank_model_or_route": None})
    assert cleared.status_code == HTTPStatus.OK, cleared.text
    routed = await client.patch(kb_url(kb_id), json={"ocr_model_or_route": "@ocr"})
    assert routed.status_code == HTTPStatus.OK, routed.text
    assert routed.json()["ocr_model_or_route"] == "@ocr"


@pytest.mark.security
async def test_migration_start_needs_use_on_target_space_model(
    kapp: KnowledgeTestApp, models: Models
) -> None:
    owner = await create_user(kapp.factory, "owner")
    kb_id: uuid.UUID = await seed_served_library(kapp.factory, kapp.model_hub, owner_id=owner.id)
    client = await kapp.login(owner)
    url = kb_url(kb_id, "space-migrations")

    _assert_denied(await client.post(url, json={"target_space_id": NEW_SPACE}))
    assert await _migration_count(kapp.factory) == 0
    denied = await audit_rows(kapp.factory, "authz.denied")
    assert [row.resource_id for row in denied] == [models.embed_revoked]

    missing = await client.post(url, json={"target_space_id": UNKNOWN_SPACE})
    assert missing.status_code == HTTPStatus.BAD_REQUEST, missing.text
    assert missing.json()["code"] == "EMBEDDING_SPACE_NOT_FOUND"

    started = await client.post(url, json={"target_space_id": OTHER_SPACE})
    assert started.status_code == HTTPStatus.ACCEPTED, started.text
    assert await _migration_count(kapp.factory) == 1
