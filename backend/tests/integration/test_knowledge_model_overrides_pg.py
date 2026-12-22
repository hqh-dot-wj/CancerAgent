"""自选模型也要有「使用」（真实 PostgreSQL + SQL 版 IAM，agent-v1.md 第 18.6 节）。

命中测试、评测作业自选的重排和改写模型，合成评测题、生成段落问题选的模型：没有使用权时
403 PERMISSION_DENIED、什么都不做，并记一条资源列是模型的拒绝审计；有使用权的照常执行。
不自选、用库上配的模型时不查，库上配的模型后来收回了授权也照常执行。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from fastapi import APIRouter
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge.api import paragraphs as paragraphs_api
from app.knowledge.tables import EvalRunTable, KnowledgeBaseTable
from app.model_hub.domain import ModelCategory
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app
from tests.helpers.knowledge_bases_support import audit_rows
from tests.helpers.knowledge_fakes import chat_response
from tests.helpers.knowledge_retrieval_app import (
    RERANK_ROUTE,
    Library,
    k3_router,
    open_library,
)
from tests.helpers.knowledge_retrieval_corpus import MANUAL, corpus_hub
from tests.helpers.model_hub_seed import revoke_everyone, seed_model, seed_provider

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

QUERY = MANUAL[2]
QUESTIONS = '{"questions": ["升级前要做什么", "数据库怎么备份"]}'


@dataclass(frozen=True)
class Models:
    chat_ok: str
    chat_revoked: str
    rerank_ok: str
    rerank_revoked: str


def _router() -> APIRouter:
    """命中测试、评测两个子路由再加段落接口；app 挂载时加生产前缀。"""
    router = k3_router()
    router.include_router(paragraphs_api.router)
    return router


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    configured = test_settings.model_copy(update={"knowledge_rerank_default_route": RERANK_ROUTE})
    harness = build_knowledge_app(
        _router(), pg_session_factory, settings=configured, model_hub=corpus_hub(1)
    )
    try:
        yield harness
    finally:
        await harness.aclose()


@pytest.fixture
async def library(kapp: KnowledgeTestApp) -> Library:
    return await open_library(kapp)


@pytest.fixture
async def models(kapp: KnowledgeTestApp) -> Models:
    async with kapp.factory() as session:
        provider_id = await seed_provider(session)
        chat_ok = await seed_model(session, provider_id, "对话")
        chat_revoked = await seed_model(session, provider_id, "对话-收回")
        rerank_ok = await seed_model(session, provider_id, "重排", category=ModelCategory.RERANK)
        rerank_revoked = await seed_model(
            session, provider_id, "重排-收回", category=ModelCategory.RERANK
        )
        for resource_id in (chat_revoked, rerank_revoked):
            await revoke_everyone(session, resource_id)
        await session.commit()
    return Models(chat_ok, chat_revoked, rerank_ok, rerank_revoked)


def _assert_denied(response: httpx.Response) -> None:
    assert response.status_code == HTTPStatus.FORBIDDEN, response.text
    assert response.json()["code"] == "PERMISSION_DENIED"


async def _denied_models(factory: Factory) -> list[str | None]:
    rows = await audit_rows(factory, "authz.denied")
    return [row.resource_id for row in rows if row.resource_type == "model"]


async def _run_count(factory: Factory) -> int:
    async with factory() as session:
        return int((await session.execute(select(func.count(EvalRunTable.id)))).scalar_one())


def _questions_url(library: Library) -> str:
    doc = library.doc
    return library.url(
        "documents", doc.document_id, "paragraphs", doc.paragraph_ids[2], "questions", "generate"
    )


@pytest.mark.security
async def test_hit_test_overrides_need_use(
    kapp: KnowledgeTestApp, library: Library, models: Models
) -> None:
    client = library.editor_client
    url = library.url("hit-test")

    def hit(**options: Any) -> dict[str, Any]:
        return {"query": QUERY, "options": options}

    _assert_denied(await client.post(url, json=hit(rerank_model_or_route=models.rerank_revoked)))
    _assert_denied(
        await client.post(
            url, json=hit(rewrite_query=True, query_model_or_route=models.chat_revoked)
        )
    )
    assert kapp.model_hub.rerank_calls == []
    assert await _denied_models(kapp.factory) == [models.rerank_revoked, models.chat_revoked]

    allowed = await client.post(url, json=hit(rerank_model_or_route=models.rerank_ok))
    assert allowed.status_code == HTTPStatus.OK, allowed.text
    assert allowed.json()["trace"]["rerank"]["model_or_route"] == models.rerank_ok
    default = await client.post(url, json={"query": QUERY})
    assert default.status_code == HTTPStatus.OK, default.text


@pytest.mark.security
async def test_eval_run_overrides_need_use(
    kapp: KnowledgeTestApp, library: Library, models: Models
) -> None:
    client = library.editor_client
    case = {"question": QUERY, "expected_paragraph_ids": [str(library.doc.paragraph_ids[2])]}
    created = await client.post(library.url("eval-cases"), json=case)
    assert created.status_code == HTTPStatus.CREATED, created.text
    url = library.url("eval-runs")

    revoked = {"options": {"rerank_model_or_route": models.rerank_revoked}}
    _assert_denied(await client.post(url, json=revoked))
    assert (await _run_count(kapp.factory), kapp.queue.sent) == (0, [])
    assert await _denied_models(kapp.factory) == [models.rerank_revoked]

    # 不自选时不查，由 test_knowledge_eval_api_pg.py 覆盖；同一时间只能有一个进行中的作业
    usable = {"options": {"rerank_model_or_route": models.rerank_ok}}
    queued = await client.post(url, json=usable)
    assert queued.status_code == HTTPStatus.ACCEPTED, queued.text
    assert queued.json()["options"]["rerank_model_or_route"] == models.rerank_ok


@pytest.mark.security
async def test_synthesize_model_needs_use(
    kapp: KnowledgeTestApp, library: Library, models: Models
) -> None:
    kapp.model_hub.chat_handler = lambda req: chat_response(
        '{"question": "升级前要做什么？"}', model=req.model_or_route
    )
    url = library.url("eval-cases", "synthesize")

    _assert_denied(
        await library.editor_client.post(
            url, json={"model_or_route": models.chat_revoked, "count": 1}
        )
    )
    assert kapp.model_hub.chat_calls == []
    assert await _denied_models(kapp.factory) == [models.chat_revoked]

    allowed = await library.editor_client.post(
        url, json={"model_or_route": models.chat_ok, "count": 1}
    )
    assert allowed.status_code == HTTPStatus.OK, allowed.text
    assert [call.model_or_route for call in kapp.model_hub.chat_calls] == [models.chat_ok]


@pytest.mark.security
async def test_question_generation_checks_only_chosen_model(
    kapp: KnowledgeTestApp, library: Library, models: Models
) -> None:
    kapp.model_hub.chat_handler = lambda req: chat_response(QUESTIONS, model=req.model_or_route)
    url = _questions_url(library)
    client = library.editor_client

    _assert_denied(
        await client.post(url, json={"model_or_route": models.chat_revoked, "save": False})
    )
    assert kapp.model_hub.chat_calls == []

    # 不自选时用库上的改写模型：库上配的后来收回了授权也照常生成
    async with kapp.factory() as session:
        await session.execute(
            update(KnowledgeBaseTable)
            .where(KnowledgeBaseTable.id == library.kb_id)
            .values(query_model_or_route=models.chat_revoked)
        )
        await session.commit()
    by_default = await client.post(url, json={"save": False})
    assert by_default.status_code == HTTPStatus.OK, by_default.text
    chosen = await client.post(url, json={"model_or_route": models.chat_ok, "save": False})
    assert chosen.status_code == HTTPStatus.OK, chosen.text
    assert [call.model_or_route for call in kapp.model_hub.chat_calls] == [
        models.chat_revoked,
        models.chat_ok,
    ]
    assert await _denied_models(kapp.factory) == [models.chat_revoked]
