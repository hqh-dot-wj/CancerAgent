"""命中测试接口（真实 PostgreSQL）：返回带引用的段落和执行详情，参数校验，读操作不记审计。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.knowledge.schemas.retrieval import QUERY_MAX_LENGTH
from tests.helpers.knowledge_app import KnowledgeTestApp
from tests.helpers.knowledge_retrieval_app import RERANK_ROUTE, Library, build_k3_app, open_library
from tests.helpers.knowledge_retrieval_corpus import MANUAL

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

BACKUP = MANUAL[2]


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
