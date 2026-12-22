"""库级统计与本库花费（knowledge-admin-v2.md 第 2.1、3.1 节，真实 PostgreSQL）。

- 统计随上传、入库、绑问法、段落启停、文档启停、失败、重试、删除变化；chunk_count 只数正文分块；
- 本库花费转调用量子门面（FakeUsage）：按 kb_id、document_id 筛选，按用途分组，数字原样到达。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.core.utils import sha256_hex
from app.knowledge.ingest.chunk_stage import run_chunk_stage
from app.knowledge.ingest.embedding import run_embed_stage
from app.knowledge.ingest.parse_stage import run_parse_stage
from app.knowledge.router import router as knowledge_router
from app.knowledge.runtime import KnowledgeWorkerContext
from app.model_hub.domain.usage import UsageGroupBy
from app.model_hub.schemas.usage import UsageGroupRowOut
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app, create_user
from tests.helpers.knowledge_bases_support import kb_url, load_document, load_kb, make_kb
from tests.helpers.knowledge_fakes import FakeModelHub, usage_totals
from tests.helpers.knowledge_ingest_support import Factory

pytestmark = pytest.mark.integration

SPACE_ID = 1
DIMS = 8
POLICY = {
    "paragraph_max_chars": 200,
    "chunk_min_chars": 20,
    "chunk_max_chars": 100,
    "overlap_sentences": 1,
}
MANUAL = "# 安装\n\n先准备依赖和运行环境, 再按顺序执行安装脚本并检查输出。\n\n# 配置\n\n" + (
    "配置网关的访问密钥, 权限范围按最小授权填写, 保存后立即生效。"
)
OTHER = "另一份文档：常见问题与排查步骤的说明，内容和第一份完全不同。"


@dataclass
class Library:
    kb_id: uuid.UUID
    client: httpx.AsyncClient
    worker: KnowledgeWorkerContext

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


@pytest.fixture
async def library(kapp: KnowledgeTestApp) -> Library:
    owner = await create_user(kapp.factory, "stats_owner")
    kb_id = await make_kb(kapp.factory, owner, space_id=SPACE_ID, chunk_policy=POLICY)
    worker = KnowledgeWorkerContext(
        settings=kapp.settings,
        session_factory=kapp.factory,
        storage=kapp.storage,
        queue=kapp.queue,
        model_hub_factory=lambda _session: kapp.model_hub,
    )
    return Library(kb_id, await kapp.login(owner), worker)


async def upload(kapp: KnowledgeTestApp, lib: Library, name: str, data: bytes) -> str:
    """走接口直传：建上传、放对象、完成上传；返回文档 id。"""
    body = {"filename": name, "size_bytes": len(data), "sha256": sha256_hex(data)}
    created = await lib.client.post(lib.url("documents", "uploads"), json=body)
    assert created.status_code == HTTPStatus.CREATED, created.text
    document_id: str = created.json()["document"]["id"]
    kapp.storage.upload(created.json()["upload"]["fields"]["key"], data)
    return document_id


async def counts(kapp: KnowledgeTestApp, lib: Library) -> dict[str, Any]:
    resp = await lib.client.get(lib.url())
    assert resp.status_code == HTTPStatus.OK, resp.text
    body = resp.json()
    names = (
        "document_count",
        "paragraph_count",
        "chunk_count",
        "question_count",
        "storage_bytes",
        "processing_count",
        "failed_count",
    )
    return {name: body[name] for name in names}


async def ingest(lib: Library, document_id: str) -> None:
    target = uuid.UUID(document_id)
    await run_parse_stage(lib.worker, target)
    await run_chunk_stage(lib.worker, target)
    await run_embed_stage(lib.worker, target)


async def test_counts_follow_document_lifecycle(kapp: KnowledgeTestApp, library: Library) -> None:
    data = MANUAL.encode()
    first = await upload(kapp, library, "手册.md", data)
    uploading = await counts(kapp, library)
    assert (uploading["document_count"], uploading["processing_count"]) == (1, 1)
    assert uploading["storage_bytes"] == len(data)
    done = await library.client.post(library.url("documents", first, "complete"))
    assert done.status_code == HTTPStatus.OK, done.text

    await ingest(library, first)
    ready = await counts(kapp, library)
    assert ready == {
        "document_count": 1,
        "paragraph_count": 2,
        "chunk_count": 2,
        "question_count": 0,
        "storage_bytes": len(data),
        "processing_count": 0,
        "failed_count": 0,
    }
    kb = await load_kb(kapp.factory, library.kb_id)
    row = await load_document(kapp.factory, first)
    assert kb is not None and row is not None and kb.content_updated_at == row.updated_at

    paragraphs = (await library.client.get(library.url("documents", first, "paragraphs"))).json()
    para_id = paragraphs["items"][0]["id"]
    bound = await library.client.post(
        library.url("documents", first, "paragraphs", para_id, "questions"),
        json={"questions": ["装之前要准备什么"]},
    )
    assert bound.status_code == HTTPStatus.CREATED, bound.text
    with_question = await counts(kapp, library)
    assert (with_question["chunk_count"], with_question["question_count"]) == (2, 1)
    detail = (await library.client.get(library.url("documents", first))).json()
    assert (detail["chunk_count"], detail["question_count"]) == (2, 1)

    toggled = await library.client.patch(
        library.url("documents", first, "paragraphs", para_id), json={"enabled": False}
    )
    assert toggled.status_code == HTTPStatus.OK, toggled.text
    one_off = await counts(kapp, library)
    assert (one_off["paragraph_count"], one_off["chunk_count"], one_off["question_count"]) == (
        1,
        1,
        0,
    )
    await library.client.post(library.url("documents", first, "disable"))
    disabled = await counts(kapp, library)
    assert (disabled["paragraph_count"], disabled["chunk_count"]) == (0, 0)
    await library.client.post(library.url("documents", first, "enable"))
    assert (await counts(kapp, library))["paragraph_count"] == 1


async def test_failure_retry_and_delete(kapp: KnowledgeTestApp, library: Library) -> None:
    data = OTHER.encode()
    broken = await upload(kapp, library, "坏文件.txt", data)
    assert (await library.client.post(library.url("documents", broken, "complete"))).is_success
    row = await load_document(kapp.factory, broken)
    assert row is not None
    del kapp.storage.objects[row.storage_key]  # 解析时原文件不见了：以 STORAGE_ERROR 失败

    await run_parse_stage(library.worker, uuid.UUID(broken))
    failed = await counts(kapp, library)
    assert (failed["processing_count"], failed["failed_count"]) == (0, 1)
    before = await load_document(kapp.factory, broken)
    assert before is not None and set(before.stage_timings) == {"parse"}

    retried = await library.client.post(library.url("documents", broken, "retry"))
    assert retried.status_code == HTTPStatus.OK, retried.text
    assert (retried.json()["stage_timings"], retried.json()["ready_at"]) == ({}, None)
    after = await load_document(kapp.factory, broken)
    assert after is not None and after.build_started_at is not None
    assert before.build_started_at is not None and after.build_started_at > before.build_started_at
    requeued = await counts(kapp, library)
    assert (requeued["processing_count"], requeued["failed_count"]) == (1, 0)

    deleted = await library.client.delete(library.url("documents", broken))
    assert deleted.status_code == HTTPStatus.ACCEPTED
    gone = await counts(kapp, library)
    assert gone == {
        "document_count": 0,
        "paragraph_count": 0,
        "chunk_count": 0,
        "question_count": 0,
        "storage_bytes": 0,
        "processing_count": 0,
        "failed_count": 0,
    }


def group_row(key: str | None, **values: float) -> UsageGroupRowOut:
    return UsageGroupRowOut(**usage_totals(**values).model_dump(), key=key, label="不该出现")


async def test_usage_filters_by_kb_and_document_and_groups_by_purpose(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    usage = kapp.model_hub.usage
    usage.totals = usage_totals(calls=5, failed_calls=1, input_tokens=900, cost_cny=0.42)
    usage.rows[UsageGroupBy.PURPOSE] = [
        group_row("ingest_embed", calls=3, input_tokens=800, cost_cny=0.3),
        group_row(None, calls=2, input_tokens=100, cost_cny=0.12),
    ]
    document_id = uuid.uuid4()
    resp = await library.client.get(
        library.url("usage"), params={"days": 7, "document_id": str(document_id).upper()}
    )
    assert resp.status_code == HTTPStatus.OK, resp.text
    body = resp.json()
    assert (body["calls"], body["failed_calls"], body["input_tokens"], body["cost_cny"]) == (
        5,
        1,
        900,
        0.42,
    )
    assert [(row["purpose"], row["calls"], row["cost_cny"]) for row in body["by_purpose"]] == [
        ("ingest_embed", 3, 0.3),
        (None, 2, 0.12),
    ]
    assert all("label" not in row and "key" not in row for row in body["by_purpose"])
    summary, groups = usage.queries
    assert summary == groups
    assert (summary.kb_id, summary.document_id) == (str(library.kb_id), str(document_id))
    assert (summary.until - summary.since).days == 7

    whole = await library.client.get(library.url("usage"))
    assert whole.status_code == HTTPStatus.OK
    assert usage.queries[-1].document_id is None
    assert (usage.queries[-1].until - usage.queries[-1].since).days == 30

    bad = await library.client.get(library.url("usage"), params={"document_id": "not-a-uuid"})
    assert bad.status_code == HTTPStatus.NOT_FOUND
    assert bad.json()["code"] == "DOCUMENT_NOT_FOUND"
    too_long = await library.client.get(library.url("usage"), params={"days": 91})
    assert too_long.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
