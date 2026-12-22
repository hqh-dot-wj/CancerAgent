"""文档管理的新接口（knowledge-admin-v2.md 第 3.2–3.4 节，真实 PostgreSQL）。

列表筛选（标签、来源、过期）、标签统计、批量操作（部分失败不影响其他、只记一条审计）、
下载链接（带原文件名、记审计）、分块列表、术语搜索。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.utils import utcnow
from app.iam.permissions import Level
from app.knowledge import task_names
from app.knowledge.enums import DocumentSourceType, DocumentStatus
from app.knowledge.router import router as knowledge_router
from app.knowledge.tables import ChunkTable, ChunkVectorTable, DocumentTable
from app.knowledge.vectors import SpaceLayout
from tests.helpers.knowledge_app import (
    KnowledgeTestApp,
    build_knowledge_app,
    create_user,
    grant_kb,
)
from tests.helpers.knowledge_bases_support import audit_rows, kb_url, load_document, load_kb
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.knowledge_ingest_support import Factory
from tests.helpers.knowledge_seed import seed_chunks, seed_document, seed_kb, seed_vectors

pytestmark = pytest.mark.integration

SPACE_ID = 1
DIMS = 8


@dataclass
class Library:
    kb_id: uuid.UUID
    editor: httpx.AsyncClient
    viewer: httpx.AsyncClient
    docs: dict[str, uuid.UUID]

    def url(self, *parts: object) -> str:
        return kb_url(self.kb_id, *parts)


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    hub = FakeModelHub()
    hub.add_space(SPACE_ID, dims=DIMS)
    harness = build_knowledge_app(
        knowledge_router, pg_session_factory, settings=test_settings, prefix="", model_hub=hub
    )
    try:
        yield harness
    finally:
        await harness.aclose()


async def _seed(kapp: KnowledgeTestApp, owner_id: str) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """四份文档：两份就绪带分块和向量，一份 FAQ 已过期，一份上传中。"""
    past = utcnow() - timedelta(days=1)
    async with kapp.factory() as session:
        kb = await seed_kb(session, owner_id=owner_id, space_id=SPACE_ID)
        manual = await seed_document(session, kb, name="产品 手册.pdf", tags=["产品", "安装"])
        guide = await seed_document(session, kb, name="指南.txt", tags=["产品"])
        faq = await seed_document(
            session,
            kb,
            name="常见问题.md",
            tags=["客服"],
            source_type=DocumentSourceType.FAQ.value,
            expires_at=past,
        )
        uploading = await seed_document(
            session, kb, name="草稿.txt", status=DocumentStatus.UPLOADING, active_version=0
        )
        await seed_chunks(session, manual, ["安装前先准备依赖", "配置网关的访问密钥"])
        await seed_chunks(session, guide, ["常见问题与排查"])
        layout = SpaceLayout.from_space(kapp.model_hub.spaces[SPACE_ID])
        await seed_vectors(session, kb_id=kb.id, layout=layout, hub=kapp.model_hub)
        await session.commit()
    docs = {"manual": manual.id, "guide": guide.id, "faq": faq.id, "uploading": uploading.id}
    return kb.id, docs


@pytest.fixture
async def library(kapp: KnowledgeTestApp) -> Library:
    owner = await create_user(kapp.factory, "admin_owner")
    editor = await create_user(kapp.factory, "admin_editor")
    viewer = await create_user(kapp.factory, "admin_viewer")
    kb_id, docs = await _seed(kapp, owner.id)
    await grant_kb(kapp.factory, str(kb_id), editor, Level.EDIT)
    await grant_kb(kapp.factory, str(kb_id), viewer, Level.VIEW)
    return Library(kb_id, await kapp.login(editor), await kapp.login(viewer), docs)


async def names(lib: Library, **params: Any) -> list[str]:
    resp = await lib.viewer.get(lib.url("documents"), params=params)
    assert resp.status_code == HTTPStatus.OK, resp.text
    return sorted(item["name"] for item in resp.json()["items"])


async def test_list_filters_by_tags_source_and_expiry(library: Library) -> None:
    assert await names(library, tags=["安装", "客服"]) == ["产品 手册.pdf", "常见问题.md"]
    assert await names(library, tags=["产品"], q="指南") == ["指南.txt"]
    assert await names(library, source_type="faq") == ["常见问题.md"]
    assert await names(library, expired="true") == ["常见问题.md"]
    assert await names(library, expired="false") == ["产品 手册.pdf", "指南.txt", "草稿.txt"]
    assert await names(library, tags=["没有这个"]) == []
    bad = await library.viewer.get(library.url("documents"), params={"tags": ["a\u200bb"]})
    assert bad.status_code == HTTPStatus.BAD_REQUEST
    assert bad.json()["code"] == "DOCUMENT_TAG_INVALID"


async def test_document_tags_count_alive_documents(library: Library) -> None:
    resp = await library.viewer.get(library.url("document-tags"))
    assert resp.status_code == HTTPStatus.OK, resp.text
    assert resp.json() == [
        {"tag": "产品", "count": 2},
        {"tag": "安装", "count": 1},
        {"tag": "客服", "count": 1},
    ]


async def chunk_flags(factory: Factory, document_id: uuid.UUID) -> tuple[set[bool], set[bool]]:
    chunk = select(ChunkTable.enabled).where(ChunkTable.document_id == document_id)
    vector = select(ChunkVectorTable.enabled).where(ChunkVectorTable.document_id == document_id)
    async with factory() as session:
        chunks = set((await session.execute(chunk)).scalars())
        vectors = set((await session.execute(vector)).scalars())
    return chunks, vectors


async def batch(lib: Library, action: str, ids: list[uuid.UUID], **extra: Any) -> dict[str, Any]:
    body = {"document_ids": [str(item) for item in ids], "action": action, **extra}
    resp = await lib.editor.post(lib.url("documents", "batch"), json=body)
    assert resp.status_code == HTTPStatus.OK, resp.text
    result: dict[str, Any] = resp.json()
    return result


async def test_batch_toggle_and_tags_with_partial_failures(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    docs = library.docs
    unknown = uuid.uuid4()
    off = await batch(library, "disable", [docs["manual"], docs["guide"], unknown, docs["manual"]])
    assert sorted(off["succeeded"]) == sorted([str(docs["manual"]), str(docs["guide"])])
    assert off["failed"] == [{"document_id": str(unknown), "code": "DOCUMENT_NOT_FOUND"}]
    assert await chunk_flags(kapp.factory, docs["manual"]) == ({False}, {False})
    kb = await load_kb(kapp.factory, library.kb_id)
    assert kb is not None and (kb.chunk_count, kb.paragraph_count) == (0, 0)

    on = await batch(library, "enable", [docs["manual"]])
    assert (on["succeeded"], on["failed"]) == ([str(docs["manual"])], [])
    assert await chunk_flags(kapp.factory, docs["manual"]) == ({True}, {True})
    assert await chunk_flags(kapp.factory, docs["guide"]) == ({False}, {False})

    added = await batch(library, "add_tags", [docs["guide"], docs["faq"]], tags=["新", "产品"])
    assert added["failed"] == []
    guide = await load_document(kapp.factory, docs["guide"])
    assert guide is not None and guide.tags == ["产品", "新"]
    removed = await batch(library, "remove_tags", [docs["guide"]], tags=["产品"])
    assert removed["failed"] == []
    guide = await load_document(kapp.factory, docs["guide"])
    assert guide is not None and guide.tags == ["新"]
    crowded = [f"标签{n}" for n in range(20)]
    overflow = await batch(library, "add_tags", [docs["faq"]], tags=crowded)
    assert overflow["failed"] == [{"document_id": str(docs["faq"]), "code": "DOCUMENT_TAG_INVALID"}]

    expires = (utcnow() + timedelta(days=30)).isoformat()
    timed = await batch(library, "set_expires", [docs["faq"]], expires_at=expires)
    assert timed["failed"] == []
    cleared = await batch(library, "set_expires", [docs["faq"]], expires_at=None)
    assert cleared["failed"] == []
    faq = await load_document(kapp.factory, docs["faq"])
    assert faq is not None and faq.expires_at is None

    rows = await audit_rows(kapp.factory, "knowledge.document.batch")
    assert [row.summary for row in rows[:2]] == [
        {"action": "disable", "count": 2, "failed": 1},
        {"action": "enable", "count": 1, "failed": 0},
    ]
    assert len(rows) == 7


async def test_batch_delete_marks_deleting_and_queues_purges(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    docs = library.docs
    first = await batch(library, "delete", [docs["manual"], docs["uploading"]])
    assert first["failed"] == []
    for key in ("manual", "uploading"):
        row = await load_document(kapp.factory, docs[key])
        assert row is not None and row.status == DocumentStatus.DELETING.value
    assert await chunk_flags(kapp.factory, docs["manual"]) == ({False}, {False})
    purges = [task for task in kapp.queue.take() if task.name == task_names.PURGE_DOCUMENT]
    assert sorted(task.args for task in purges) == sorted(
        [(str(docs["manual"]),), (str(docs["uploading"]),)]
    )
    kb = await load_kb(kapp.factory, library.kb_id)
    assert kb is not None and kb.document_count == 2

    again = await batch(library, "delete", [docs["manual"]])
    assert (again["succeeded"], again["failed"]) == ([str(docs["manual"])], [])
    assert kapp.queue.take() == []  # 已在删除：不重复投递
    conflict = await batch(library, "enable", [docs["manual"], docs["guide"]])
    assert conflict["failed"] == [
        {"document_id": str(docs["manual"]), "code": "DOCUMENT_STATE_CONFLICT"}
    ]
    assert conflict["succeeded"] == [str(docs["guide"])]


async def test_batch_rejects_bad_requests_and_viewers(library: Library) -> None:
    url = library.url("documents", "batch")
    no_tags = {"document_ids": [str(library.docs["guide"])], "action": "add_tags"}
    assert (await library.editor.post(url, json=no_tags)).status_code == 422
    too_many = {"document_ids": [str(uuid.uuid4()) for _ in range(101)], "action": "enable"}
    assert (await library.editor.post(url, json=too_many)).status_code == 422
    viewer = await library.viewer.post(
        url, json={"document_ids": [str(library.docs["guide"])], "action": "enable"}
    )
    assert viewer.status_code == HTTPStatus.FORBIDDEN


async def test_download_link_carries_filename_and_is_audited(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    manual_id = library.docs["manual"]
    resp = await library.viewer.get(library.url("documents", manual_id, "download"))
    assert resp.status_code == HTTPStatus.OK, resp.text
    body = resp.json()
    row = await load_document(kapp.factory, manual_id)
    assert row is not None
    assert body["filename"] == "产品 手册.pdf"
    assert body["url"].endswith(f"&filename={quote('产品 手册.pdf', safe='')}")
    assert kapp.storage.presigned[-1] == row.storage_key
    [audit] = await audit_rows(kapp.factory, "knowledge.document.download")
    assert audit.summary == {"document_id": str(manual_id), "name": "产品 手册.pdf"}
    assert audit.resource_id == str(library.kb_id)

    uploading = await library.viewer.get(
        library.url("documents", library.docs["uploading"], "download")
    )
    assert uploading.status_code == HTTPStatus.CONFLICT
    assert uploading.json()["code"] == "DOCUMENT_STATE_CONFLICT"
    missing = await library.viewer.get(library.url("documents", uuid.uuid4(), "download"))
    assert missing.status_code == HTTPStatus.NOT_FOUND


async def test_chunks_page_by_position_and_filter_by_paragraph(library: Library) -> None:
    url = library.url("documents", library.docs["manual"], "chunks")
    first = (await library.viewer.get(url, params={"limit": 1})).json()
    assert (first["total"], first["has_more"]) == (2, True)
    [chunk] = first["items"]
    assert (chunk["position"], chunk["source_type"], chunk["content"], chunk["enabled"]) == (
        0,
        0,
        "安装前先准备依赖",
        True,
    )
    rest = (await library.viewer.get(url, params={"cursor": first["next_cursor"]})).json()
    assert [item["content"] for item in rest["items"]] == ["配置网关的访问密钥"]
    assert rest["has_more"] is False
    only = (await library.viewer.get(url, params={"paragraph_id": chunk["paragraph_id"]})).json()
    assert [item["id"] for item in only["items"]] == [chunk["id"]]
    bad = await library.viewer.get(url, params={"paragraph_id": "nope"})
    assert bad.status_code == HTTPStatus.NOT_FOUND
    assert bad.json()["code"] == "PARAGRAPH_NOT_FOUND"
    empty = await library.viewer.get(library.url("documents", library.docs["uploading"], "chunks"))
    assert empty.json()["items"] == []


async def test_terms_search_matches_term_or_synonym(library: Library) -> None:
    created = await library.editor.post(
        library.url("terms"),
        json={"terms": ["红冲 = 费用冲销, 冲红", "API 网关", "100%达标"]},
    )
    assert created.status_code == HTTPStatus.OK, created.text

    async def search(q: str) -> list[str]:
        resp = await library.viewer.get(library.url("terms"), params={"q": q})
        assert resp.status_code == HTTPStatus.OK, resp.text
        return sorted(item["term"] for item in resp.json()["items"])

    assert await search("冲销") == ["红冲"]
    assert await search("ＡＰＩ") == ["api 网关"]  # 按 fold：全角、大小写都不影响
    assert await search("红") == ["红冲"]
    assert await search("%") == ["100%达标"]  # 通配符按字面匹配
    assert await search("_") == []
    assert len(await search("  ")) == 3


async def test_document_detail_counts_only_body_chunks(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    manual_id = library.docs["manual"]
    async with kapp.factory() as session:
        doc = await session.get(DocumentTable, manual_id)
        assert doc is not None
        doc.removed_paragraph_shas = ["a" * 64]
        await session.commit()
    detail = (await library.viewer.get(library.url("documents", manual_id))).json()
    assert (detail["paragraph_count"], detail["chunk_count"], detail["question_count"]) == (2, 2, 0)
    assert detail["removed_paragraph_count"] == 1
    assert (detail["edited_paragraph_count"], detail["added_paragraph_count"]) == (0, 0)
