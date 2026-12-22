"""手工修改的继承（knowledge-admin-v2.md 第 4 节，真实 PostgreSQL）。

接口改段、补段、删段之后重建：
- 重新分块（源文件不变）：手改、删除保持，手工新增接在最后；
- 换了源文件再重新解析：这几段变了，手改被覆盖、删除的按新内容恢复，计数并出告警；
  再重新分块一次，上次的告警被换掉。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update

from app.core.config import Settings
from app.core.utils import sha256_hex
from app.knowledge.enums import DocumentStatus
from app.knowledge.ingest.chunk_stage import run_chunk_stage
from app.knowledge.ingest.embedding import run_embed_stage
from app.knowledge.ingest.parse_stage import run_parse_stage
from app.knowledge.router import router as knowledge_router
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.tables import DocumentTable, ParagraphTable
from app.knowledge.text import paragraph_sha
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app, create_user
from tests.helpers.knowledge_bases_support import kb_url, load_document
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.knowledge_ingest_support import Factory
from tests.helpers.knowledge_seed import seed_document, seed_kb

pytestmark = pytest.mark.integration

SPACE_ID = 1
DIMS = 8
POLICY = {
    "paragraph_max_chars": 200,
    "chunk_min_chars": 20,
    "chunk_max_chars": 100,
    "overlap_sentences": 1,
}
# 解析会做 NFKC（全角标点转半角），源文件里只用半角标点，断言才能按原文比较
P1 = "第一章介绍产品的安装方式和准备事项, 包括依赖与运行环境的检查。"
P2 = "第二章说明怎样配置网关的访问密钥, 以及权限范围的设置方法。"
P3 = "第三章列出常见问题与排查步骤, 帮助定位部署失败的具体原因。"
P4 = "第四章记录版本的变更历史, 以及升级时需要注意的兼容事项。"
P2_EDITED = "第二章（手改）配置网关访问密钥时，先在控制台创建密钥再填写。"
P2_NEW = "第二章(新版)网关改用统一身份认证, 不再需要单独配置访问密钥。"
P3_NEW = "第三章(新版)常见问题移到在线帮助中心, 这里只保留排查入口。"
ADDED = "附录：手工补充的一段说明，记录内部联系人和值班电话的查询方式。"


def source(*paragraphs: str) -> bytes:
    """每段一个小节：同一节里的短段会被并成一段。"""
    sections = (f"# 第{n}节\n\n{text}" for n, text in enumerate(paragraphs, start=1))
    return "\n\n".join(sections).encode("utf-8")


@dataclass
class Doc:
    kb_id: uuid.UUID
    document_id: uuid.UUID
    client: httpx.AsyncClient
    worker: KnowledgeWorkerContext

    def url(self, *parts: object) -> str:
        return kb_url(self.kb_id, "documents", self.document_id, *parts)

    async def rebuild(self, *, reparse: bool) -> None:
        resp = await self.client.post(self.url("reindex"), json={"reparse": reparse})
        assert resp.status_code == HTTPStatus.OK, resp.text
        if reparse:
            await run_parse_stage(self.worker, self.document_id)
        await run_chunk_stage(self.worker, self.document_id)
        await run_embed_stage(self.worker, self.document_id)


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


def worker_of(kapp: KnowledgeTestApp) -> KnowledgeWorkerContext:
    """和接口共用同一套替身：接口写的、worker 读的是同一个对象存储和模型中心。"""
    return KnowledgeWorkerContext(
        settings=kapp.settings,
        session_factory=kapp.factory,
        storage=kapp.storage,
        queue=kapp.queue,
        model_hub_factory=lambda _session: kapp.model_hub,
    )


@pytest.fixture
async def doc(kapp: KnowledgeTestApp) -> Doc:
    """跑完整条流水线的就绪文档：四段，各一个分块。"""
    owner = await create_user(kapp.factory, "manual_owner")
    data = source(P1, P2, P3, P4)
    async with kapp.factory() as session:
        kb = await seed_kb(session, owner_id=owner.id, space_id=SPACE_ID, chunk_policy=POLICY)
        row = await seed_document(
            session,
            kb,
            name="手册.md",
            status=DocumentStatus.PROCESSING,
            active_version=0,
            data=data,
            stage="parse",
        )
        await session.commit()
    kapp.storage.upload(row.storage_key, data)
    built = Doc(kb.id, row.id, await kapp.login(owner), worker_of(kapp))
    await run_parse_stage(built.worker, row.id)
    await run_chunk_stage(built.worker, row.id)
    await run_embed_stage(built.worker, row.id)
    parsed = [(text, "parsed") for text in (P1, P2, P3, P4)]
    assert await serving(kapp.factory, row.id) == parsed
    return built


async def serving(factory: Factory, document_id: uuid.UUID) -> list[tuple[str, str]]:
    """在线版本的段落：(正文, origin)，按位置。"""
    doc_row = await load_document(factory, document_id)
    assert doc_row is not None and doc_row.status == DocumentStatus.READY.value
    stmt = (
        select(ParagraphTable.content, ParagraphTable.origin)
        .where(
            ParagraphTable.document_id == document_id,
            ParagraphTable.doc_version == doc_row.active_version,
        )
        .order_by(ParagraphTable.position)
    )
    async with factory() as session:
        return [(content, origin) for content, origin in (await session.execute(stmt)).all()]


async def paragraph_ids(doc: Doc) -> dict[str, str]:
    resp = await doc.client.get(doc.url("paragraphs"))
    assert resp.status_code == HTTPStatus.OK, resp.text
    return {item["content"]: item["id"] for item in resp.json()["items"]}


async def edit_add_delete(doc: Doc) -> None:
    """改 P2 两次（origin_sha 始终是源文件的哈希）、补一段、删 P3。"""
    ids = await paragraph_ids(doc)
    first = await doc.client.patch(doc.url("paragraphs", ids[P2]), json={"content": "第二章草稿"})
    assert first.status_code == HTTPStatus.OK, first.text
    assert first.json()["origin"] == "edited"
    second = await doc.client.patch(doc.url("paragraphs", ids[P2]), json={"content": P2_EDITED})
    assert second.status_code == HTTPStatus.OK, second.text
    added = await doc.client.post(doc.url("paragraphs"), json={"title_path": [], "content": ADDED})
    assert added.status_code == HTTPStatus.CREATED, added.text
    assert added.json()["origin"] == "added"
    gone = await doc.client.delete(doc.url("paragraphs", ids[P3]))
    assert gone.status_code == HTTPStatus.NO_CONTENT, gone.text


async def origin_sha_of(factory: Factory, document_id: uuid.UUID, content: str) -> str | None:
    stmt = select(ParagraphTable.origin_sha).where(
        ParagraphTable.document_id == document_id, ParagraphTable.content == content
    )
    async with factory() as session:
        return (await session.execute(stmt)).scalar_one()


async def report_of(factory: Factory, document_id: uuid.UUID) -> tuple[dict[str, Any], list[str]]:
    row = await load_document(factory, document_id)
    assert row is not None
    return row.parse_report.get("manual", {}), list(row.parse_report.get("warnings", []))


async def test_rechunk_keeps_edits_removals_and_added(kapp: KnowledgeTestApp, doc: Doc) -> None:
    await edit_add_delete(doc)
    assert await origin_sha_of(kapp.factory, doc.document_id, P2_EDITED) == paragraph_sha(P2)
    detail = (await doc.client.get(doc.url())).json()
    assert (
        detail["edited_paragraph_count"],
        detail["added_paragraph_count"],
        detail["removed_paragraph_count"],
    ) == (1, 1, 1)
    assert (detail["paragraph_count"], detail["chunk_count"], detail["question_count"]) == (4, 4, 0)

    await doc.rebuild(reparse=False)

    assert await serving(kapp.factory, doc.document_id) == [
        (P1, "parsed"),
        (P2_EDITED, "edited"),
        (P4, "parsed"),
        (ADDED, "added"),
    ]
    assert await origin_sha_of(kapp.factory, doc.document_id, P2_EDITED) == paragraph_sha(P2)
    row = await load_document(kapp.factory, doc.document_id)
    assert row is not None and row.removed_paragraph_shas == [paragraph_sha(P3)]
    manual, warnings = await report_of(kapp.factory, doc.document_id)
    assert manual == {"kept_edited": 1, "kept_added": 1, "kept_removed": 1, "overridden": 0}
    assert not any(code.startswith("manual_overridden") for code in warnings)
    # 只重新分块：阶段时间清空后只记了分块和向量化
    assert set(row.stage_timings) == {"chunk", "embed"}


async def replace_source(kapp: KnowledgeTestApp, doc: Doc, data: bytes) -> None:
    """换源文件（如网页刷新后重新抓取）：对象和 sha256、大小一起换。"""
    row = await load_document(kapp.factory, doc.document_id)
    assert row is not None
    kapp.storage.upload(row.storage_key, data)
    await set_document(kapp.factory, doc.document_id, sha256=sha256_hex(data), size_bytes=len(data))


async def set_document(factory: Factory, document_id: uuid.UUID, **values: Any) -> None:
    async with factory() as session:
        await session.execute(
            update(DocumentTable).where(DocumentTable.id == document_id).values(**values)
        )
        await session.commit()


async def test_changed_source_overrides_and_warns(kapp: KnowledgeTestApp, doc: Doc) -> None:
    await edit_add_delete(doc)
    await replace_source(kapp, doc, source(P1, P2_NEW, P3_NEW, P4))

    await doc.rebuild(reparse=True)

    assert await serving(kapp.factory, doc.document_id) == [
        (P1, "parsed"),
        (P2_NEW, "parsed"),
        (P3_NEW, "parsed"),
        (P4, "parsed"),
        (ADDED, "added"),
    ]
    row = await load_document(kapp.factory, doc.document_id)
    assert row is not None and row.removed_paragraph_shas == []
    manual, warnings = await report_of(kapp.factory, doc.document_id)
    assert manual == {"kept_edited": 0, "kept_added": 1, "kept_removed": 0, "overridden": 2}
    assert "manual_overridden:2" in warnings
    assert row.parse_report["plugin"] == "markdown"  # 按键合并，解析阶段写的内容还在
    assert set(row.stage_timings) == {"parse", "chunk", "embed"}
    assert {entry["runs"] for entry in row.stage_timings.values()} == {1}
    assert row.build_started_at is not None and row.ready_at is not None
    assert row.ready_at > row.build_started_at

    # 再重新分块：没有可覆盖的手改了，上次的告警被换掉，别的告警原样保留
    other = "figures_not_described:1"
    report = dict(row.parse_report) | {"warnings": [*warnings, other]}
    await set_document(kapp.factory, doc.document_id, parse_report=report)
    await doc.rebuild(reparse=False)
    manual, warnings = await report_of(kapp.factory, doc.document_id)
    assert manual == {"kept_edited": 0, "kept_added": 1, "kept_removed": 0, "overridden": 0}
    assert warnings == [other]
