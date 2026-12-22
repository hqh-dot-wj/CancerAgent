"""知识库接口（真实 PostgreSQL）：新建、列表可见性与翻页、详情、修改、删除、整库重建。

每个写接口同时核对：表里的状态、同事务写下的审计、提交之后投递的任务。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError
from app.iam.permissions import Level
from app.knowledge import task_names
from app.knowledge.api.bases import MODEL_DEFAULTS_PATH
from app.knowledge.bases_service import ensure_kb_writable, lock_kb
from app.knowledge.enums import DocumentStatus, KnowledgeBaseStatus
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.knowledge.vectors.layout import partition_name
from tests.helpers.knowledge_app import KnowledgeTestApp, create_user
from tests.helpers.knowledge_bases_support import (
    KB_COLLECTION_URL,
    SPACE_ID,
    audit_rows,
    build_k2b_app,
    kb_url,
    load_kb,
    make_kb,
)
from tests.helpers.knowledge_fakes import SentTask
from tests.helpers.knowledge_seed import seed_document, seed_kb

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

OWNER_ACTIONS = ["delete", "edit", "grant", "transfer", "use", "view"]
MANAGER_ACTIONS = ["delete", "grant", "transfer"]


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    harness = build_k2b_app(pg_session_factory, test_settings)
    try:
        yield harness
    finally:
        await harness.aclose()


async def _count(factory: Factory, entity: type[Any]) -> int:
    async with factory() as session:
        return int(await session.scalar(select(func.count()).select_from(entity)) or 0)


# ---------------------------------------------------------------- 新建


async def test_create_returns_the_row_builds_the_partition_and_audits(
    kapp: KnowledgeTestApp,
) -> None:
    owner = await create_user(kapp.factory, "owner", permissions={"knowledge.create"})
    client = await kapp.login(owner)
    payload = {"name": " 产品手册 ", "space_id": SPACE_ID, "chunk_policy": {"chunk_max_chars": 900}}
    response = await client.post(KB_COLLECTION_URL, json=payload)
    assert response.status_code == HTTPStatus.CREATED, response.text
    body = response.json()
    assert (body["name"], body["owner_id"], body["status"]) == ("产品手册", owner.id, "active")
    assert body["allow_external_parse"] is False  # 不传时取配置默认值
    assert body["chunk_policy"]["chunk_max_chars"] == 900
    assert body["retrieval_defaults"]["top_n"] == 5
    assert body["my_actions"] == OWNER_ACTIONS
    assert (body["document_count"], body["chunk_count"]) == (0, 0)
    row = await load_kb(kapp.factory, uuid.UUID(body["id"]))
    assert row is not None and (row.term_version, row.version) == (0, 1)
    async with kapp.factory() as session:
        exists = await session.scalar(
            text("SELECT to_regclass(:name) IS NOT NULL"), {"name": partition_name(SPACE_ID)}
        )
    assert exists is True
    [audit] = await audit_rows(kapp.factory, "knowledge.base.create")
    assert (audit.category, audit.outcome, audit.actor_id) == ("knowledge", "success", owner.id)
    assert (audit.resource_type, audit.resource_id, audit.resource_name) == (
        "knowledge_base",
        body["id"],
        "产品手册",
    )
    assert audit.summary == {
        "space_id": SPACE_ID,
        "parse_mode": "auto",
        "allow_external_parse": False,
        "figure_mode": "off",
    }


async def test_create_validates_the_space_and_keeps_explicit_flags(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner", permissions={"knowledge.create"})
    client = await kapp.login(owner)
    missing = await client.post(KB_COLLECTION_URL, json={"name": "库", "space_id": 99})
    assert missing.status_code == HTTPStatus.BAD_REQUEST
    assert missing.json()["code"] == "EMBEDDING_SPACE_NOT_FOUND"
    assert await _count(kapp.factory, KnowledgeBaseTable) == 0
    invalid = await client.post(KB_COLLECTION_URL, json={"name": "库\u200b", "space_id": SPACE_ID})
    assert invalid.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    created = await client.post(
        KB_COLLECTION_URL,
        json={"name": "外部解析库", "space_id": SPACE_ID, "allow_external_parse": True},
    )
    assert created.status_code == HTTPStatus.CREATED
    assert created.json()["allow_external_parse"] is True


# ---------------------------------------------------------------- 列表与详情


async def test_list_follows_the_management_visibility(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    other = await create_user(kapp.factory, "other")
    viewer = await create_user(kapp.factory, "viewer")
    stranger = await create_user(kapp.factory, "stranger")
    manager = await create_user(kapp.factory, "manager", permissions={"knowledge.manage_any"})
    reader = await create_user(kapp.factory, "reader", permissions={"knowledge.read_any"})
    mine = await make_kb(kapp.factory, owner, name="产品手册", viewers=((viewer, Level.VIEW),))
    theirs = await make_kb(kapp.factory, other, name="运维手册")
    await make_kb(kapp.factory, owner, name="删除中", status=KnowledgeBaseStatus.DELETING.value)

    async def visible(user: Any, **params: str) -> list[tuple[str, list[str]]]:
        client = await kapp.login(user)
        response = await client.get(KB_COLLECTION_URL, params=params)
        assert response.status_code == HTTPStatus.OK, response.text
        return [(item["id"], item["my_actions"]) for item in response.json()["items"]]

    assert await visible(owner) == [(str(mine), OWNER_ACTIONS)]
    assert await visible(viewer) == [(str(mine), ["view"])]
    assert await visible(stranger) == []
    assert await visible(manager) == [(str(theirs), MANAGER_ACTIONS), (str(mine), MANAGER_ACTIONS)]
    assert await visible(reader) == [(str(theirs), ["view"]), (str(mine), ["view"])]
    assert await visible(manager, q=" 运维 ") == [(str(theirs), MANAGER_ACTIONS)]
    assert await visible(manager, q="%") == []  # 通配符按字面匹配


async def test_list_pages_by_cursor(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    ids = [await make_kb(kapp.factory, owner, name=f"库{index}") for index in range(3)]
    client = await kapp.login(owner)
    first = (await client.get(KB_COLLECTION_URL, params={"limit": 2})).json()
    assert [item["id"] for item in first["items"]] == [str(ids[2]), str(ids[1])]
    assert (first["has_more"], first["total"]) == (True, 3)
    second = (
        await client.get(KB_COLLECTION_URL, params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert [item["id"] for item in second["items"]] == [str(ids[0])]
    assert (second["has_more"], second["next_cursor"], second["total"]) == (False, None, 3)
    broken = await client.get(KB_COLLECTION_URL, params={"cursor": "broken"})
    assert broken.status_code == HTTPStatus.BAD_REQUEST
    assert broken.json()["code"] == "INVALID_CURSOR"


async def test_detail_reports_my_actions_and_hides_deleting(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    editor = await create_user(kapp.factory, "editor")
    kb_id = await make_kb(kapp.factory, owner, viewers=((editor, Level.EDIT),))
    deleting = await make_kb(kapp.factory, owner, status=KnowledgeBaseStatus.DELETING.value)
    client = await kapp.login(editor)
    response = await client.get(kb_url(kb_id))
    assert response.status_code == HTTPStatus.OK
    assert response.json()["my_actions"] == ["edit", "use", "view"]
    owner_client = await kapp.login(owner)
    hidden = await owner_client.get(kb_url(deleting))
    assert hidden.status_code == HTTPStatus.NOT_FOUND


async def test_model_defaults_follow_the_config(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """只要求登录；路径排在 /{kb_id} 前面，不会被当成知识库 id 而 404。"""
    routes = {
        "knowledge_ocr_default_route": "",
        "knowledge_rerank_default_route": "@rerank",
        "knowledge_figure_default_route": "",
    }
    harness = build_k2b_app(pg_session_factory, test_settings.model_copy(update=routes))
    try:
        client = await harness.login(await create_user(harness.factory, "nobody"))
        response = await client.get(KB_COLLECTION_URL + MODEL_DEFAULTS_PATH)
        assert response.status_code == HTTPStatus.OK, response.text
        assert response.json() == {"ocr": False, "rerank": True, "figure": False}
    finally:
        await harness.aclose()


# ---------------------------------------------------------------- 修改


async def test_update_writes_only_changed_fields(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    kb_id = await make_kb(kapp.factory, owner, description="旧描述")
    client = await kapp.login(owner)
    response = await client.patch(
        kb_url(kb_id),
        json={
            "name": "新名字",
            "description": None,
            "parse_mode": "ocr",
            "retrieval_defaults": {"top_n": 8},
            "access_controlled": False,
        },
    )
    assert response.status_code == HTTPStatus.OK, response.text
    body = response.json()
    assert (body["name"], body["description"], body["parse_mode"]) == ("新名字", None, "ocr")
    assert body["retrieval_defaults"]["top_n"] == 8
    row = await load_kb(kapp.factory, kb_id)
    assert row is not None and row.version == 2
    [audit] = await audit_rows(kapp.factory, "knowledge.base.update")
    assert audit.summary == {
        "fields": ["description", "name", "parse_mode", "retrieval_defaults"],
        "changes": {
            "name": {"from": "产品手册", "to": "新名字"},
            "parse_mode": {"from": "auto", "to": "ocr"},
        },
    }
    unchanged = await client.patch(kb_url(kb_id), json={"name": "新名字"})
    assert unchanged.status_code == HTTPStatus.OK
    assert len(await audit_rows(kapp.factory, "knowledge.base.update")) == 1
    row = await load_kb(kapp.factory, kb_id)
    assert row is not None and row.version == 2
    null_name = await client.patch(kb_url(kb_id), json={"name": None})
    assert null_name.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


async def test_editor_can_update_but_not_delete(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    editor = await create_user(kapp.factory, "editor")
    kb_id = await make_kb(kapp.factory, owner, viewers=((editor, Level.EDIT),))
    client = await kapp.login(editor)
    updated = await client.patch(kb_url(kb_id), json={"allow_external_parse": True})
    assert updated.status_code == HTTPStatus.OK
    assert updated.json()["allow_external_parse"] is True
    denied = await client.delete(kb_url(kb_id))
    assert denied.status_code == HTTPStatus.FORBIDDEN


async def test_writes_racing_a_delete_get_409(pg_session_factory: Factory) -> None:
    """守卫之后才开始删除的库：写操作锁行、读状态时报 409。"""
    async with pg_session_factory() as session:
        kb = await seed_kb(session, status=KnowledgeBaseStatus.DELETING.value)
        await session.commit()
    async with pg_session_factory() as session:
        with pytest.raises(AppError) as by_status:
            await ensure_kb_writable(session, kb.id)
        with pytest.raises(AppError) as by_lock:
            await lock_kb(session, kb.id, exclusive=True)
        missing = uuid.uuid4()
        with pytest.raises(AppError) as gone:
            await lock_kb(session, missing, exclusive=False)
    assert by_status.value.code == by_lock.value.code == "KNOWLEDGE_BASE_DELETING"
    assert by_lock.value.status_code == HTTPStatus.CONFLICT
    assert gone.value.code == "RESOURCE_NOT_FOUND"


# ---------------------------------------------------------------- 删除


async def test_delete_marks_deleting_then_dispatches_purge(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    kb_id = await make_kb(kapp.factory, owner, document_count=2, chunk_count=7)
    client = await kapp.login(owner)
    response = await client.delete(kb_url(kb_id))
    assert response.status_code == HTTPStatus.ACCEPTED
    assert response.content == b""
    row = await load_kb(kapp.factory, kb_id)
    assert row is not None and (row.status, row.version) == ("deleting", 2)
    assert kapp.queue.take() == [SentTask(task_names.PURGE_KNOWLEDGE_BASE, (str(kb_id),), None)]
    [audit] = await audit_rows(kapp.factory, "knowledge.base.delete")
    assert audit.summary == {"document_count": 2, "chunk_count": 7}
    assert (await client.get(kb_url(kb_id))).status_code == HTTPStatus.NOT_FOUND
    again = await client.delete(kb_url(kb_id))
    assert again.status_code == HTTPStatus.NOT_FOUND
    assert kapp.queue.sent == []


async def test_manage_any_deletes_without_reading(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    manager = await create_user(kapp.factory, "manager", permissions={"knowledge.manage_any"})
    kb_id = await make_kb(kapp.factory, owner)
    client = await kapp.login(manager)
    # 基本信息给，详情页据 my_actions 只显示授权和删除；文档要 view
    detail = await client.get(kb_url(kb_id))
    assert detail.status_code == HTTPStatus.OK, detail.text
    assert detail.json()["my_actions"] == ["delete", "grant", "transfer"]
    documents = await client.get(f"{kb_url(kb_id)}/documents")
    assert documents.status_code == HTTPStatus.FORBIDDEN
    patched = await client.patch(kb_url(kb_id), json={"name": "改"})
    assert patched.status_code == HTTPStatus.FORBIDDEN
    assert (await client.delete(kb_url(kb_id))).status_code == HTTPStatus.ACCEPTED
    [audit] = await audit_rows(kapp.factory, "knowledge.base.delete")
    assert audit.actor_id == manager.id


async def test_failed_dispatch_keeps_the_committed_state(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    kb_id = await make_kb(kapp.factory, owner)
    kapp.queue.fail = True
    client = await kapp.login(owner)
    assert (await client.delete(kb_url(kb_id))).status_code == HTTPStatus.ACCEPTED
    row = await load_kb(kapp.factory, kb_id)
    assert row is not None and row.status == "deleting"  # 巡检按表状态补投


# ---------------------------------------------------------------- 整库重建


async def _seed_mixed_documents(factory: Factory, kb_id: uuid.UUID) -> dict[str, uuid.UUID]:
    async with factory() as session:
        kb = await session.get(KnowledgeBaseTable, kb_id)
        assert kb is not None
        docs = {
            "ready_a": await seed_document(session, kb, name="a.txt"),
            "ready_b": await seed_document(session, kb, name="b.txt"),
            "failed": await seed_document(
                session, kb, name="c.txt", status=DocumentStatus.FAILED, stage="embed"
            ),
            "processing": await seed_document(
                session, kb, name="d.txt", status=DocumentStatus.PROCESSING, stage="parse"
            ),
        }
        await session.commit()
        return {key: doc.id for key, doc in docs.items()}


async def _documents(factory: Factory, kb_id: uuid.UUID) -> dict[uuid.UUID, DocumentTable]:
    async with factory() as session:
        stmt = select(DocumentTable).where(DocumentTable.kb_id == kb_id)
        return {doc.id: doc for doc in (await session.execute(stmt)).scalars().all()}


@pytest.mark.parametrize(
    ("body", "stage", "task"),
    [
        (None, "chunk", task_names.CHUNK_DOCUMENT),
        ({"reparse": False}, "chunk", task_names.CHUNK_DOCUMENT),
        ({"reparse": True}, "parse", task_names.PARSE_DOCUMENT),
    ],
)
async def test_reindex_restarts_ready_documents_only(
    kapp: KnowledgeTestApp, body: dict[str, bool] | None, stage: str, task: str
) -> None:
    owner = await create_user(kapp.factory, "owner")
    kb_id = await make_kb(kapp.factory, owner)
    docs = await _seed_mixed_documents(kapp.factory, kb_id)
    client = await kapp.login(owner)
    response = await client.post(kb_url(kb_id, "reindex"), json=body)
    assert response.status_code == HTTPStatus.ACCEPTED, response.text
    assert response.json() == {"queued": 2}
    after = await _documents(kapp.factory, kb_id)
    for key in ("ready_a", "ready_b"):
        doc = after[docs[key]]
        assert (doc.status, doc.stage, doc.attempts) == ("processing", stage, 0)
        assert doc.active_version == 1  # 旧版本照常提供检索
    assert (after[docs["failed"]].status, after[docs["failed"]].stage) == ("failed", "embed")
    assert after[docs["processing"]].stage == "parse"
    sent = kapp.queue.take()
    assert {item.name for item in sent} == {task}
    assert sorted(item.args for item in sent) == sorted(
        [(str(docs["ready_a"]),), (str(docs["ready_b"]),)]
    )
    [audit] = await audit_rows(kapp.factory, "knowledge.base.reindex")
    assert audit.summary == {"reparse": stage == "parse", "queued": 2}
