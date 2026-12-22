"""多源导入（FAQ 直导、受控网页导入/增量刷新）与文档标签/有效期更新的 PostgreSQL 集成测试。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from http import HTTPStatus

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.storage import raw_document_key
from app.knowledge import task_names
from app.knowledge.ingest.chunk_stage import run_chunk_stage
from app.knowledge.ingest.embedding import run_embed_stage
from app.knowledge.ingest.parse_stage import run_parse_stage
from app.knowledge.router import router as knowledge_router
from app.knowledge.runtime import KnowledgeWorkerContext
from app.model_hub.domain import UsagePurpose
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app, create_user
from tests.helpers.knowledge_bases_support import kb_url
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.knowledge_seed import seed_kb

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

SPACE_ID = 1
DIMS = 32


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


def _worker_ctx(kapp: KnowledgeTestApp) -> KnowledgeWorkerContext:
    return KnowledgeWorkerContext(
        session_factory=kapp.factory,
        storage=kapp.storage,
        queue=kapp.queue,
        settings=kapp.settings,
        model_hub_factory=lambda _session: kapp.model_hub,
    )


async def test_faq_import_embeds_and_retrieves_by_similar_question(
    kapp: KnowledgeTestApp,
) -> None:
    owner = await create_user(kapp.factory, "faq_owner")
    client = await kapp.login(owner)
    async with kapp.factory() as session:
        kb = await seed_kb(session, owner_id=owner.id, space_id=SPACE_ID)
        await session.commit()
        kb_id = kb.id

    payload = {
        "name": "人事常见问题",
        "tags": ["HR", "考勤", "HR"],
        "items": [
            {
                "category": "假期管理",
                "question": "员工带薪年休假怎么计算？",
                "similar_questions": ["刚入职有没有PTO假期", "年假能休多少天"],
                "answer": "累计工作已满1年不满10年的，年休假5天；已满10年不满20年的，年休假10天。",
            }
        ],
    }
    created = await client.post(kb_url(kb_id, "documents", "faq"), json=payload)
    assert created.status_code == HTTPStatus.CREATED, created.text
    doc = created.json()
    assert doc["source_type"] == "faq"
    assert doc["tags"] == ["HR", "考勤"]
    assert doc["stage"] == "embed"
    assert kapp.queue.names() == [task_names.EMBED_DOCUMENT]
    kapp.queue.take()

    # 运行 worker embed -> finalize，文档变为 ready，按相似问法即可搜出完整标准答案
    await run_embed_stage(_worker_ctx(kapp), uuid.UUID(doc["id"]))
    detail = (await client.get(kb_url(kb_id, "documents", doc["id"]))).json()
    assert detail["status"] == "ready"
    assert detail["paragraph_count"] == 1

    hit = await client.post(kb_url(kb_id, "hit-test"), json={"query": "刚入职有没有PTO假期"})
    assert hit.status_code == HTTPStatus.OK
    assert "年休假5天" in hit.json()["results"][0]["content"]


FAQ_ITEMS = [
    {"category": "假期", "question": "年假怎么算", "answer": "累计工作满一年的年假为五天。"},
    {"category": "假期", "question": "病假要证明吗", "answer": "病假需要提供医院开具的证明。"},
    {"question": "食堂几点开", "answer": "食堂午餐从十一点半开始供应。"},
]
FAQ_MARKDOWN = (
    "# 假期\n\n## 年假怎么算\n\n累计工作满一年的年假为五天。\n\n"
    "## 病假要证明吗\n\n病假需要提供医院开具的证明。\n\n"
    "# 食堂几点开\n\n食堂午餐从十一点半开始供应。\n"
)


async def test_faq_markdown_keeps_categories_for_reparse_and_dedupe(
    kapp: KnowledgeTestApp,
) -> None:
    owner = await create_user(kapp.factory, "faq_md_owner")
    client = await kapp.login(owner)
    async with kapp.factory() as session:
        kb = await seed_kb(session, owner_id=owner.id, space_id=SPACE_ID)
        await session.commit()
        kb_id = kb.id
    faq_url = kb_url(kb_id, "documents", "faq")
    created = await client.post(faq_url, json={"name": "制度问答", "items": FAQ_ITEMS})
    assert created.status_code == HTTPStatus.CREATED, created.text
    doc_id = created.json()["id"]
    raw = kapp.storage.objects[raw_document_key(str(kb_id), doc_id, "制度问答.md")]
    assert raw.data.decode("utf-8") == FAQ_MARKDOWN  # 同一分类只写一次标题

    # 入库向量化记在上传人名下：用途 ingest_embed，带库和文档
    wctx = _worker_ctx(kapp)
    await run_embed_stage(wctx, uuid.UUID(doc_id))
    attributions = kapp.model_hub.attributed("embed")
    assert attributions
    for item in attributions:
        assert (item.purpose, item.kb_id, item.document_id, item.user_id) == (
            UsagePurpose.INGEST_EMBED,
            str(kb_id),
            doc_id,
            owner.id,
        )

    # 只有分类不同的再导一次：原文件不同，不算重复
    renamed = [{**item, "category": "休假"} if "category" in item else item for item in FAQ_ITEMS]
    again = await client.post(faq_url, json={"name": "制度问答二", "items": renamed})
    assert again.status_code == HTTPStatus.CREATED, again.text

    # 重新解析之后，标题路径里还有分类
    kapp.queue.take()
    reparse = await client.post(
        kb_url(kb_id, "documents", doc_id, "reindex"), json={"reparse": True}
    )
    assert reparse.status_code == HTTPStatus.OK, reparse.text
    await run_parse_stage(wctx, uuid.UUID(doc_id))
    await run_chunk_stage(wctx, uuid.UUID(doc_id))
    await run_embed_stage(wctx, uuid.UUID(doc_id))
    listed = await client.get(kb_url(kb_id, "documents", doc_id, "paragraphs"))
    assert [item["title_path"] for item in listed.json()["items"]] == [
        ["假期", "年假怎么算"],
        ["假期", "病假要证明吗"],
        ["食堂几点开"],
    ]


async def test_web_import_external_gate_incremental_refresh_and_meta_patch(
    kapp: KnowledgeTestApp,
) -> None:
    owner = await create_user(kapp.factory, "web_owner")
    client = await kapp.login(owner)
    async with kapp.factory() as session:
        kb = await seed_kb(
            session, owner_id=owner.id, space_id=SPACE_ID, allow_external_parse=False
        )
        await session.commit()
        kb_id = kb.id

    page_url = "https://docs.example.com/policy/travel"
    kapp.web_fetcher.set_html(
        page_url,
        "<html><head><title>2026差旅管理办法</title></head>"
        "<body><h1>差旅总则</h1><p>高铁二等座可直接预订无需特批。</p></body></html>",
    )

    # 1. 未开启 allow_external_parse 时拒绝外部网页抓取
    denied = await client.post(kb_url(kb_id, "documents", "web"), json={"url": page_url})
    assert denied.status_code == HTTPStatus.BAD_REQUEST
    assert denied.json()["code"] == "WEB_REQUIRES_EXTERNAL_PARSE"

    # 2. 开启后抓取成功并自动提取 <title> 作为文档名
    await client.patch(kb_url(kb_id), json={"allow_external_parse": True})
    imported = await client.post(
        kb_url(kb_id, "documents", "web"), json={"url": page_url, "tags": ["制度"]}
    )
    assert imported.status_code == HTTPStatus.CREATED, imported.text
    doc_id = imported.json()["id"]
    assert imported.json()["name"] == "2026差旅管理办法.html"
    assert imported.json()["source_type"] == "web"
    assert imported.json()["source_url"] == page_url
    kapp.queue.take()

    wctx = _worker_ctx(kapp)
    doc_uuid = uuid.UUID(doc_id)
    await run_parse_stage(wctx, doc_uuid)
    await run_chunk_stage(wctx, doc_uuid)
    await run_embed_stage(wctx, doc_uuid)
    kapp.queue.take()

    # 3. 网页未变更时刷新：changed=False，零任务投递
    same = await client.post(kb_url(kb_id, "documents", doc_id, "refresh"))
    assert same.status_code == HTTPStatus.OK
    assert same.json()["changed"] is False
    assert kapp.queue.sent == []

    # 4. 网页内容更新后刷新：changed=True，触发重建
    kapp.web_fetcher.set_html(
        page_url,
        "<html><head><title>2026差旅管理办法</title></head>"
        "<body><h1>差旅总则</h1><p>国际航班需提前七天经分管副总裁审批。</p></body></html>",
    )
    changed = await client.post(kb_url(kb_id, "documents", doc_id, "refresh"))
    assert changed.status_code == HTTPStatus.OK
    assert changed.json()["changed"] is True
    assert kapp.queue.names() == [task_names.PARSE_DOCUMENT]

    # 5. 在线更新文档标签与过期时间
    future = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    patched = await client.patch(
        kb_url(kb_id, "documents", doc_id), json={"tags": ["差旅", "最新"], "expires_at": future}
    )
    assert patched.status_code == HTTPStatus.OK
    assert patched.json()["tags"] == ["差旅", "最新"]
    assert patched.json()["expires_at"] is not None
