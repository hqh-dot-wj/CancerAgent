"""文档接口（真实 PostgreSQL）：直传上传与完成、去重、列表与详情、段落、重试、重建、启停、删除。

每个写接口同时核对：表里的状态、审计（成功同事务、拒绝独立事务）、提交之后投递的任务。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.pagination import CursorPayload, encode_cursor
from app.core.utils import sha256_hex, utcnow
from app.iam.permissions import Level
from app.knowledge import task_names
from app.knowledge.documents_service import UPLOAD_COMPLETE_GRACE
from app.knowledge.enums import DocumentStatus
from app.knowledge.ingest.reconcile import UPLOAD_GRACE
from app.knowledge.tables import ChunkTable, ChunkVectorTable, DocumentTable, KnowledgeBaseTable
from app.knowledge.vectors import SpaceLayout
from tests.helpers.knowledge_app import KnowledgeTestApp, create_user, grant_kb
from tests.helpers.knowledge_bases_support import (
    SPACE_ID,
    audit_rows,
    build_k2b_app,
    kb_url,
    load_document,
    load_kb,
    make_kb,
)
from tests.helpers.knowledge_fakes import SentTask
from tests.helpers.knowledge_seed import seed_chunks, seed_document, seed_vectors

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

DATA = "安装前先准备依赖\n配置网关的访问密钥\n".encode()
CONTENTS = ("安装前先准备依赖", "配置网关的访问密钥", "常见问题与排查")


@dataclass(frozen=True)
class Library:
    """一个知识库：所有者建库，编辑者登录后操作。"""

    kb_id: uuid.UUID
    client: httpx.AsyncClient


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    harness = build_k2b_app(pg_session_factory, test_settings)
    try:
        yield harness
    finally:
        await harness.aclose()


@pytest.fixture
async def library(kapp: KnowledgeTestApp) -> Library:
    owner = await create_user(kapp.factory, "owner")
    editor = await create_user(kapp.factory, "editor")
    kb_id = await make_kb(kapp.factory, owner, viewers=((editor, Level.EDIT),))
    return Library(kb_id=kb_id, client=await kapp.login(editor))


def upload_body(name: str = "手册.txt", data: bytes = DATA, **overrides: Any) -> dict[str, Any]:
    return {"filename": name, "size_bytes": len(data), "sha256": sha256_hex(data)} | overrides


async def seed_in(
    factory: Factory, kb_id: uuid.UUID, *, chunks: tuple[str, ...] = (), **fields: Any
) -> DocumentTable:
    """直接写表造一个文档；给了 chunks 时按当前版本写段落和分块。"""
    async with factory() as session:
        kb = await session.get(KnowledgeBaseTable, kb_id)
        assert kb is not None
        document = await seed_document(session, kb, **fields)
        if chunks:
            await seed_chunks(session, document, chunks)
        await session.commit()
        return document


async def chunk_flags(factory: Factory, document_id: uuid.UUID) -> tuple[set[bool], set[bool]]:
    """这个文档的分块、向量各自的 enabled 取值集合。"""
    async with factory() as session:
        chunks = await session.scalars(
            select(ChunkTable.enabled).where(ChunkTable.document_id == document_id)
        )
        vectors = await session.scalars(
            select(ChunkVectorTable.enabled).where(ChunkVectorTable.document_id == document_id)
        )
        return set(chunks.all()), set(vectors.all())


async def failures(factory: Factory, action: str) -> list[str | None]:
    return [row.error_code for row in await audit_rows(factory, action) if row.outcome == "failure"]


# ---------------------------------------------------------------- 上传与完成


async def test_upload_then_complete_moves_to_parse(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    created = await library.client.post(
        kb_url(library.kb_id, "documents", "uploads"), json=upload_body()
    )
    assert created.status_code == HTTPStatus.CREATED, created.text
    body = created.json()
    document = body["document"]
    assert (document["status"], document["stage"], document["active_version"]) == (
        "uploading",
        None,
        0,
    )
    assert (document["name"], document["mime_type"], document["enabled"]) == (
        "手册.txt",
        "text/plain",
        True,
    )
    key = body["upload"]["fields"]["key"]
    assert key == f"raw/{library.kb_id}/{document['id']}/手册.txt"
    assert body["upload"]["fields"]["x-max-bytes"] == str(len(DATA))  # 上限就是声明的大小
    assert kapp.storage.presigned == [key]
    [audit] = await audit_rows(kapp.factory, "knowledge.document.upload")
    assert audit.summary == {
        "document_id": document["id"],
        "name": "手册.txt",
        "size_bytes": len(DATA),
    }
    assert audit.resource_id == str(library.kb_id)

    complete_url = kb_url(library.kb_id, "documents", document["id"], "complete")
    missing = await library.client.post(complete_url)
    assert missing.status_code == HTTPStatus.CONFLICT
    assert missing.json()["code"] == "UPLOAD_INCOMPLETE"
    assert await failures(kapp.factory, "knowledge.document.complete") == ["UPLOAD_INCOMPLETE"]
    kapp.storage.upload(key, DATA[:-1])
    short = await library.client.post(complete_url)
    assert short.json()["code"] == "UPLOAD_INCOMPLETE"
    row = await load_document(kapp.factory, document["id"])
    assert row is not None and row.status == "uploading"  # 可以重传

    kapp.storage.upload(key, DATA)
    done = await library.client.post(complete_url)
    assert done.status_code == HTTPStatus.OK, done.text
    assert (done.json()["status"], done.json()["stage"]) == ("processing", "parse")
    assert kapp.queue.take() == [SentTask(task_names.PARSE_DOCUMENT, (document["id"],), None)]
    successes = [
        row
        for row in await audit_rows(kapp.factory, "knowledge.document.complete")
        if row.outcome == "success"
    ]
    assert [row.summary for row in successes] == [{"document_id": document["id"]}]
    again = await library.client.post(complete_url)
    assert again.status_code == HTTPStatus.CONFLICT
    assert again.json()["code"] == "DOCUMENT_STATE_CONFLICT"
    assert kapp.queue.sent == []


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"filename": "setup.exe"}, "UNSUPPORTED_FILE_TYPE"),
        ({"filename": "README"}, "UNSUPPORTED_FILE_TYPE"),
        ({"filename": "../.."}, "UNSUPPORTED_FILE_TYPE"),
        ({"size_bytes": 10**12}, "FILE_TOO_LARGE"),
    ],
)
async def test_upload_policy_rejections_are_audited(
    kapp: KnowledgeTestApp, library: Library, overrides: dict[str, Any], code: str
) -> None:
    response = await library.client.post(
        kb_url(library.kb_id, "documents", "uploads"), json=upload_body(**overrides)
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
    assert response.json()["code"] == code
    assert await failures(kapp.factory, "knowledge.document.upload") == [code]
    async with kapp.factory() as session:
        assert await session.scalar(select(func.count()).select_from(DocumentTable)) == 0
    assert kapp.storage.presigned == []


async def test_duplicate_upload_points_at_the_existing_document(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    uploads = kb_url(library.kb_id, "documents", "uploads")
    first = (await library.client.post(uploads, json=upload_body())).json()["document"]
    duplicate = await library.client.post(uploads, json=upload_body(name="副本.md"))
    assert duplicate.status_code == HTTPStatus.CONFLICT
    assert duplicate.json()["code"] == "DOCUMENT_DUPLICATE"
    assert first["id"] in duplicate.json()["detail"]
    # 同一文件可以放进别的库；本库删掉之后也可以重新上传
    owner = await create_user(kapp.factory, "owner2")
    other_kb = await make_kb(kapp.factory, owner)
    other = await (await kapp.login(owner)).post(
        kb_url(other_kb, "documents", "uploads"), json=upload_body()
    )
    assert other.status_code == HTTPStatus.CREATED
    deleted = await library.client.delete(kb_url(library.kb_id, "documents", first["id"]))
    assert deleted.status_code == HTTPStatus.ACCEPTED
    again = await library.client.post(uploads, json=upload_body())
    assert again.status_code == HTTPStatus.CREATED


# ---------------------------------------------------------------- 列表、详情、段落


async def test_list_filters_and_pages(kapp: KnowledgeTestApp, library: Library) -> None:
    ready = await seed_in(kapp.factory, library.kb_id, name="安装手册.txt")
    failed = await seed_in(
        kapp.factory, library.kb_id, name="运维.txt", status=DocumentStatus.FAILED, stage="parse"
    )
    newest = await seed_in(
        kapp.factory, library.kb_id, name="安装_附录.md", status=DocumentStatus.PROCESSING
    )
    url = kb_url(library.kb_id, "documents")

    async def ids(**params: Any) -> list[str]:
        response = await library.client.get(url, params=params)
        assert response.status_code == HTTPStatus.OK, response.text
        return [item["id"] for item in response.json()["items"]]

    assert await ids() == [str(newest.id), str(failed.id), str(ready.id)]
    assert await ids(status="failed") == [str(failed.id)]
    assert await ids(q="安装") == [str(newest.id), str(ready.id)]
    assert await ids(q="_") == [str(newest.id)]  # 下划线按字面匹配
    page = (await library.client.get(url, params={"limit": 2})).json()
    assert (page["has_more"], page["total"]) == (True, 3)
    rest = await ids(limit=2, cursor=page["next_cursor"])
    assert rest == [str(ready.id)]
    bad_status = await library.client.get(url, params={"status": "gone"})
    assert bad_status.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


async def test_detail_counts_the_active_version_only(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    document = await seed_in(kapp.factory, library.kb_id, chunks=CONTENTS, active_version=2)
    async with kapp.factory() as session:
        await seed_chunks(session, document, ("旧版本的段落",), doc_version=1)
        await session.execute(
            update(DocumentTable)
            .where(DocumentTable.id == document.id)
            .values(parse_report={"pages": 1})
        )
        await session.commit()
    response = await library.client.get(kb_url(library.kb_id, "documents", document.id))
    assert response.status_code == HTTPStatus.OK, response.text
    body = response.json()
    assert (body["paragraph_count"], body["chunk_count"]) == (len(CONTENTS), len(CONTENTS))
    assert body["parse_report"] == {"pages": 1}
    assert body["warnings"] == []
    assert "storage_key" not in body


async def test_list_and_detail_carry_report_warnings(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    """列表不返回 parse_report，只带它的告警码：非字符串项丢掉，没有告警时是空列表。"""
    quiet = await seed_in(kapp.factory, library.kb_id, name="说明.txt")
    noisy = await seed_in(kapp.factory, library.kb_id, name="研报.pdf")
    report = {"figures": {"found": 3}, "warnings": ["figures_not_described:3", 7, None]}
    async with kapp.factory() as session:
        await session.execute(
            update(DocumentTable).where(DocumentTable.id == noisy.id).values(parse_report=report)
        )
        await session.commit()
    response = await library.client.get(kb_url(library.kb_id, "documents"))
    assert response.status_code == HTTPStatus.OK, response.text
    items = {item["id"]: item for item in response.json()["items"]}
    assert items[str(noisy.id)]["warnings"] == ["figures_not_described:3"]
    assert items[str(quiet.id)]["warnings"] == []
    assert all("parse_report" not in item for item in items.values())
    detail = (await library.client.get(kb_url(library.kb_id, "documents", noisy.id))).json()
    assert detail["warnings"] == ["figures_not_described:3"]
    assert detail["parse_report"] == report


async def test_documents_outside_the_kb_are_404(kapp: KnowledgeTestApp, library: Library) -> None:
    owner = await create_user(kapp.factory, "owner2")
    other_kb = await make_kb(kapp.factory, owner)
    foreign = await seed_in(kapp.factory, other_kb)
    for document_id in (foreign.id, uuid.uuid4(), "not-a-uuid"):
        for method, suffix in (("GET", ()), ("GET", ("paragraphs",)), ("POST", ("disable",))):
            url = kb_url(library.kb_id, "documents", document_id, *suffix)
            response = await library.client.request(method, url)
            assert response.status_code == HTTPStatus.NOT_FOUND, (document_id, suffix)
            assert response.json()["code"] == "DOCUMENT_NOT_FOUND"


async def test_paragraphs_page_in_document_order(kapp: KnowledgeTestApp, library: Library) -> None:
    document = await seed_in(kapp.factory, library.kb_id, chunks=CONTENTS)
    url = kb_url(library.kb_id, "documents", document.id, "paragraphs")
    first = (await library.client.get(url, params={"limit": 2})).json()
    assert [item["content"] for item in first["items"]] == list(CONTENTS[:2])
    assert [item["position"] for item in first["items"]] == [0, 1]
    assert (first["has_more"], first["total"]) == (True, len(CONTENTS))
    second = (
        await library.client.get(url, params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert [item["content"] for item in second["items"]] == [CONTENTS[2]]
    assert second["has_more"] is False
    bad = encode_cursor(CursorPayload(sort_value="first", id=str(uuid.uuid4())))
    invalid = await library.client.get(url, params={"cursor": bad})
    assert invalid.status_code == HTTPStatus.BAD_REQUEST
    assert invalid.json()["code"] == "INVALID_CURSOR"


# ---------------------------------------------------------------- 重试、重建


@pytest.mark.parametrize(
    ("stage", "task"),
    [
        ("embed", task_names.EMBED_DOCUMENT),
        ("ocr", task_names.OCR_SUBMIT_DOCUMENT),
        (None, task_names.PARSE_DOCUMENT),
    ],
)
async def test_retry_resumes_the_failed_stage(
    kapp: KnowledgeTestApp, library: Library, stage: str | None, task: str
) -> None:
    document = await seed_in(
        kapp.factory,
        library.kb_id,
        status=DocumentStatus.FAILED,
        stage=stage,
        attempts=3,
        error_code="EMBED_FAILED",
        error_detail="向量化失败",
        lease_token=uuid.uuid4(),
    )
    response = await library.client.post(kb_url(library.kb_id, "documents", document.id, "retry"))
    assert response.status_code == HTTPStatus.OK, response.text
    resumed = stage or "parse"
    body = response.json()
    assert (body["status"], body["stage"], body["error_code"]) == ("processing", resumed, None)
    row = await load_document(kapp.factory, document.id)
    assert row is not None and (row.attempts, row.lease_token, row.error_detail) == (0, None, None)
    assert kapp.queue.take() == [SentTask(task, (str(document.id),), None)]
    [audit] = await audit_rows(kapp.factory, "knowledge.document.retry")
    assert audit.summary == {"document_id": str(document.id), "stage": resumed}


async def test_reindex_document_needs_ready(kapp: KnowledgeTestApp, library: Library) -> None:
    chunk_doc = await seed_in(kapp.factory, library.kb_id)
    parse_doc = await seed_in(kapp.factory, library.kb_id)
    chunk_url = kb_url(library.kb_id, "documents", chunk_doc.id, "reindex")
    response = await library.client.post(chunk_url)
    assert response.status_code == HTTPStatus.OK, response.text
    assert (response.json()["stage"], response.json()["active_version"]) == ("chunk", 1)
    reparse = await library.client.post(
        kb_url(library.kb_id, "documents", parse_doc.id, "reindex"), json={"reparse": True}
    )
    assert reparse.json()["stage"] == "parse"
    assert kapp.queue.take() == [
        SentTask(task_names.CHUNK_DOCUMENT, (str(chunk_doc.id),), None),
        SentTask(task_names.PARSE_DOCUMENT, (str(parse_doc.id),), None),
    ]
    busy = await library.client.post(chunk_url)
    assert busy.status_code == HTTPStatus.CONFLICT
    assert busy.json()["code"] == "DOCUMENT_STATE_CONFLICT"
    retry_ready = await library.client.post(
        kb_url(library.kb_id, "documents", chunk_doc.id, "retry")
    )
    assert retry_ready.json()["code"] == "DOCUMENT_STATE_CONFLICT"
    audits = await audit_rows(kapp.factory, "knowledge.document.reindex")
    assert [row.summary["reparse"] for row in audits] == [False, True]


# ---------------------------------------------------------------- 启停、删除


async def test_disable_and_enable_follow_through_to_vectors(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    document = await seed_in(kapp.factory, library.kb_id, chunks=CONTENTS)
    async with kapp.factory() as session:
        layout = SpaceLayout.from_space(kapp.model_hub.spaces[SPACE_ID])
        await seed_vectors(session, kb_id=library.kb_id, layout=layout, hub=kapp.model_hub)
        await session.commit()
    assert await chunk_flags(kapp.factory, document.id) == ({True}, {True})
    base = kb_url(library.kb_id, "documents", document.id)
    disabled = await library.client.post(f"{base}/disable")
    assert disabled.status_code == HTTPStatus.OK, disabled.text
    assert disabled.json()["enabled"] is False
    assert await chunk_flags(kapp.factory, document.id) == ({False}, {False})
    assert (await library.client.post(f"{base}/disable")).status_code == HTTPStatus.OK
    assert len(await audit_rows(kapp.factory, "knowledge.document.disable")) == 1  # 重复停用不记
    enabled = await library.client.post(f"{base}/enable")
    assert enabled.json()["enabled"] is True
    assert await chunk_flags(kapp.factory, document.id) == ({True}, {True})
    [audit] = await audit_rows(kapp.factory, "knowledge.document.enable")
    assert audit.summary == {"document_id": str(document.id)}


async def test_delete_hides_the_document_then_dispatches_purge(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    document = await seed_in(kapp.factory, library.kb_id, chunks=CONTENTS, lease_token=uuid.uuid4())
    base = kb_url(library.kb_id, "documents", document.id)
    response = await library.client.delete(base)
    assert response.status_code == HTTPStatus.ACCEPTED
    assert response.content == b""
    row = await load_document(kapp.factory, document.id)
    assert row is not None and (row.status, row.lease_token) == ("deleting", None)
    assert await chunk_flags(kapp.factory, document.id) == ({False}, set())  # 检索马上看不到
    assert kapp.queue.take() == [SentTask(task_names.PURGE_DOCUMENT, (str(document.id),), None)]
    [audit] = await audit_rows(kapp.factory, "knowledge.document.delete")
    assert audit.summary == {"document_id": str(document.id), "name": document.name}
    assert (await library.client.delete(base)).status_code == HTTPStatus.ACCEPTED
    assert kapp.queue.sent == []  # 重复删除什么都不做
    for action in ("enable", "retry", "reindex"):
        conflict = await library.client.post(f"{base}/{action}")
        assert conflict.status_code == HTTPStatus.CONFLICT, action
    detail = await library.client.get(base)
    assert detail.json()["status"] == "deleting"


async def test_abandoned_upload_can_be_deleted(kapp: KnowledgeTestApp, library: Library) -> None:
    uploads = kb_url(library.kb_id, "documents", "uploads")
    document = (await library.client.post(uploads, json=upload_body())).json()["document"]
    response = await library.client.delete(kb_url(library.kb_id, "documents", document["id"]))
    assert response.status_code == HTTPStatus.ACCEPTED
    assert kapp.queue.take() == [SentTask(task_names.PURGE_DOCUMENT, (document["id"],), None)]


async def test_viewer_reads_but_cannot_upload(kapp: KnowledgeTestApp, library: Library) -> None:
    viewer = await create_user(kapp.factory, "viewer")
    await grant_kb(kapp.factory, str(library.kb_id), viewer, Level.VIEW)
    client = await kapp.login(viewer)
    assert (await client.get(kb_url(library.kb_id, "documents"))).status_code == HTTPStatus.OK
    denied = await client.post(kb_url(library.kb_id, "documents", "uploads"), json=upload_body())
    assert denied.status_code == HTTPStatus.FORBIDDEN


# ---------------------------------------------------------------- 统计列、过期上传


async def kb_counts(factory: Factory, kb_id: uuid.UUID) -> tuple[int, int]:
    kb = await load_kb(factory, kb_id)
    assert kb is not None
    return kb.document_count, kb.chunk_count


async def test_counts_follow_upload_toggle_and_delete(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    """上传、启停、删除之后，知识库行上的文档数、已启用分块数跟着刷新。"""
    uploads = kb_url(library.kb_id, "documents", "uploads")
    created = await library.client.post(uploads, json=upload_body())
    assert created.status_code == HTTPStatus.CREATED, created.text
    assert await kb_counts(kapp.factory, library.kb_id) == (1, 0)  # 上传中的也算
    document = await seed_in(kapp.factory, library.kb_id, chunks=CONTENTS)
    base = kb_url(library.kb_id, "documents", document.id)
    assert (await library.client.post(f"{base}/disable")).status_code == HTTPStatus.OK
    assert await kb_counts(kapp.factory, library.kb_id) == (2, 0)
    assert (await library.client.post(f"{base}/enable")).status_code == HTTPStatus.OK
    assert await kb_counts(kapp.factory, library.kb_id) == (2, len(CONTENTS))
    assert (await library.client.delete(base)).status_code == HTTPStatus.ACCEPTED
    assert await kb_counts(kapp.factory, library.kb_id) == (1, 0)  # 删除中的不算


def test_complete_grace_is_shorter_than_cleanup_grace() -> None:
    """完成上传的宽限必须先于巡检清理到期，否则会把已被删掉对象的文档转进解析。"""
    assert UPLOAD_COMPLETE_GRACE < UPLOAD_GRACE


async def test_stale_upload_cannot_complete(kapp: KnowledgeTestApp, library: Library) -> None:
    uploads = kb_url(library.kb_id, "documents", "uploads")
    document = (await library.client.post(uploads, json=upload_body())).json()["document"]
    ttl = timedelta(seconds=kapp.settings.knowledge_upload_url_ttl_seconds)
    stale_at = utcnow() - ttl - UPLOAD_COMPLETE_GRACE - timedelta(minutes=1)
    async with kapp.factory() as session:
        await session.execute(
            update(DocumentTable)
            .where(DocumentTable.id == uuid.UUID(document["id"]))
            .values(created_at=stale_at)
        )
        await session.commit()
    row = await load_document(kapp.factory, document["id"])
    assert row is not None
    kapp.storage.upload(row.storage_key, DATA)
    kapp.queue.take()
    response = await library.client.post(
        kb_url(library.kb_id, "documents", document["id"], "complete")
    )
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "DOCUMENT_STATE_CONFLICT"
    row = await load_document(kapp.factory, document["id"])
    assert row is not None and row.status == "uploading"
    assert kapp.queue.sent == []
