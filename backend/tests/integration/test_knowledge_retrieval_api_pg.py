"""命中测试接口（真实 PostgreSQL）：返回带引用的段落和执行详情，参数校验，读操作不记审计；
只有 view 的人用库上配的改写模型（knowledge-admin-v2.md 决策 2）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.knowledge.schemas.retrieval import QUERY_MAX_LENGTH
from app.knowledge.tables import KnowledgeBaseTable
from app.model_hub.domain import UsagePurpose
from tests.helpers.knowledge_app import KnowledgeTestApp
from tests.helpers.knowledge_fakes import chat_response
from tests.helpers.knowledge_retrieval_app import RERANK_ROUTE, Library, build_k3_app, open_library
from tests.helpers.knowledge_retrieval_corpus import MANUAL

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

BACKUP = MANUAL[2]
KB_REWRITE = "@kb-rewrite"


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    harness = build_k3_app(pg_session_factory, test_settings)
    try:
        yield harness
    finally:
        await harness.aclose()


@pytest.fixture
async def library(kapp: KnowledgeTestApp) -> Library:
    return await open_library(kapp)


async def audit_count(factory: Factory) -> int:
    async with factory() as session:
        return int(
            (await session.execute(select(func.count()).select_from(AuditLogTable))).scalar_one()
        )


async def test_viewer_gets_cited_paragraphs_and_trace(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    before = await audit_count(kapp.factory)
    response = await library.viewer_client.post(library.url("hit-test"), json={"query": BACKUP})
    assert response.status_code == HTTPStatus.OK, response.text
    body = response.json()
    top = body["results"][0]
    doc = library.doc
    assert top["paragraph_id"] == str(doc.paragraph_ids[2])
    assert (top["document_id"], top["document_name"]) == (str(doc.document_id), "手册.txt")
    assert (top["content"], top["title_path"]) == (BACKUP, ["手册"])
    assert top["chunk_ids"] == [str(doc.chunk_ids[2])]
    assert top["matched_chunks"] == [BACKUP]  # 短段只有一块，就是段落本身
    assert set(top["scores"]) == {"rrf", "rerank", "vector_distance"}
    assert top["scores"]["rerank"] is not None
    assert "content_sha" not in top
    trace = body["trace"]
    assert [route["route"] for route in trace["routes"]] == ["v:1", "kw"]
    assert trace["routes"][0]["kb_ids"] == [str(doc.kb_id)]
    assert trace["rerank"]["model_or_route"] == RERANK_ROUTE
    assert trace["options"]["rerank"] is True and trace["query_terms"]
    assert {"chunk_id", "paragraph_id", "ranks", "rrf", "rerank"} <= set(trace["candidates"][0])
    assert trace["total_ms"] >= 0
    # 执行详情的数值：token 数、预算用量、各路原始分、去向；全部融合候选都在，各有预览
    assert top["token_count"] > 0
    used = sum(item["token_count"] for item in body["results"])
    assert trace["budget"] == {"limit": 3000, "used": used}
    assert trace["rewrite"] is None and trace["neighbor_ms"] is None
    by_chunk = {item["chunk_id"]: item for item in trace["candidates"]}
    best = by_chunk[str(doc.chunk_ids[2])]
    assert best["outcome"] == "returned" and best["token_count"] == top["token_count"]
    assert set(best["route_scores"]) == set(best["ranks"]) and "v:1" in best["route_scores"]
    assert 0 <= best["route_scores"]["v:1"] <= 2  # 余弦距离
    assert {item["outcome"] for item in trace["candidates"]} <= {"returned", "top_n_cut"}
    previews = body["candidate_previews"]
    assert [item["chunk_id"] for item in previews] == list(by_chunk)
    assert "paragraph_content" not in previews[0] and previews[0]["snippet"]
    # 命中测试是读操作，不记审计
    assert await audit_count(kapp.factory) == before


async def test_options_override_kb_defaults(library: Library) -> None:
    response = await library.viewer_client.post(
        library.url("hit-test"), json={"query": BACKUP, "options": {"top_n": 1, "rerank": False}}
    )
    assert response.status_code == HTTPStatus.OK, response.text
    body = response.json()
    assert len(body["results"]) == 1
    assert body["trace"]["rerank"] is None
    assert body["trace"]["options"]["top_n"] == 1 and body["trace"]["options"]["rerank"] is False
    assert body["results"][0]["scores"]["rerank"] is None


@pytest.mark.parametrize(
    ("payload", "status", "code"),
    [
        ({"query": "   "}, HTTPStatus.BAD_REQUEST, "QUERY_EMPTY"),
        ({"query": "问" * (QUERY_MAX_LENGTH + 1)}, HTTPStatus.UNPROCESSABLE_ENTITY, None),
        ({"query": BACKUP, "options": {"top_n": 0}}, HTTPStatus.UNPROCESSABLE_ENTITY, None),
        ({}, HTTPStatus.UNPROCESSABLE_ENTITY, None),
    ],
)
async def test_invalid_requests(
    library: Library, payload: dict[str, object], status: HTTPStatus, code: str | None
) -> None:
    response = await library.viewer_client.post(library.url("hit-test"), json=payload)
    assert response.status_code == status, response.text
    if code is not None:
        assert response.json()["code"] == code


async def test_only_editors_pick_hit_test_models(kapp: KnowledgeTestApp, library: Library) -> None:
    body = {"query": BACKUP, "options": {"rerank_model_or_route": "@other-rerank"}}
    denied = await library.viewer_client.post(library.url("hit-test"), json=body)
    assert denied.status_code == HTTPStatus.FORBIDDEN, denied.text
    assert denied.json()["code"] == "HIT_TEST_MODEL_OVERRIDE_FORBIDDEN"
    async with kapp.factory() as session:
        stmt = select(AuditLogTable).where(AuditLogTable.action == "authz.denied")
        [row] = (await session.execute(stmt)).scalars().all()
    assert (row.error_code, row.resource_id) == (
        "HIT_TEST_MODEL_OVERRIDE_FORBIDDEN",
        str(library.kb_id),
    )
    assert row.actor_id == library.viewer.id

    allowed = await library.editor_client.post(library.url("hit-test"), json=body)
    assert allowed.status_code == HTTPStatus.OK, allowed.text
    assert allowed.json()["trace"]["rerank"]["model_or_route"] == "@other-rerank"
    # 查询向量、重排都记在命中测试名下，带上库，不带文档
    hub = kapp.model_hub
    for kind in ("embed", "rerank"):
        attribution = hub.attributed(kind)[-1]
        assert (attribution.purpose, attribution.kb_id, attribution.document_id) == (
            UsagePurpose.HIT_TEST,
            str(library.kb_id),
            None,
        )
        assert attribution.user_id == library.editor.id


async def _configure_kb(kapp: KnowledgeTestApp, kb_id: uuid.UUID, **values: Any) -> None:
    async with kapp.factory() as session:
        stmt = update(KnowledgeBaseTable).where(KnowledgeBaseTable.id == kb_id).values(**values)
        await session.execute(stmt)
        await session.commit()


async def _hit_test(library: Library, options: dict[str, Any] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"query": BACKUP}
    if options is not None:
        body["options"] = options
    response = await library.viewer_client.post(library.url("hit-test"), json=body)
    assert response.status_code == HTTPStatus.OK, response.text
    return dict(response.json()["trace"])


async def test_viewer_rewrites_with_the_kb_model(kapp: KnowledgeTestApp, library: Library) -> None:
    """只有 view 的人不能自选模型，但打开改写时用库上配的改写模型，计量记在本人、命中测试名下。"""
    hub = kapp.model_hub
    hub.chat_handler = lambda req: chat_response('{"queries": ["备份数据库"]}', model="qwen")
    await _configure_kb(kapp, library.kb_id, query_model_or_route=KB_REWRITE)

    trace = await _hit_test(library, {"rewrite_query": True})
    assert trace["rewrite"]["model_or_route"] == KB_REWRITE
    assert (trace["rewrite"]["resolved_model"], trace["rewrite"]["degraded"]) == ("qwen", None)
    assert trace["rewritten_queries"] == ["备份数据库"]
    assert hub.chat_calls[-1].model_or_route == KB_REWRITE
    attribution = hub.attributed("chat")[-1]
    assert (attribution.purpose, attribution.kb_id, attribution.user_id) == (
        UsagePurpose.HIT_TEST,
        str(library.kb_id),
        library.viewer.id,
    )

    # 库上默认打开改写：请求不带开关也改写；请求里关掉就不改写
    await _configure_kb(kapp, library.kb_id, retrieval_defaults={"rewrite_query": True})
    calls = len(hub.chat_calls)
    assert (await _hit_test(library))["rewrite"]["model_or_route"] == KB_REWRITE
    assert (await _hit_test(library, {"rewrite_query": False}))["rewrite"] is None
    assert len(hub.chat_calls) == calls + 1


async def test_rewrite_without_any_model_degrades(kapp: KnowledgeTestApp, library: Library) -> None:
    """改写开着、库上和请求里都没有模型：不改写、照常检索，执行详情记 no_model。"""
    trace = await _hit_test(library, {"rewrite_query": True})
    assert trace["rewrite"] == {
        "model_or_route": None,
        "resolved_model": None,
        "ms": None,
        "degraded": "no_model",
        "error": None,
    }
    assert trace["rewritten_queries"] == []
    assert kapp.model_hub.chat_calls == []
