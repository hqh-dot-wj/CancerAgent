"""换模型接口（真实 PostgreSQL + SQL 版 IAM + 真实知识库解析器）：完整生命周期、发起时的业务拒绝、
强制切换要理由、带缺口切换退回回填（409，事务照常提交）、取消后重新发起、非法状态、迁移 id 不能
跨库借道、分页。审计写进真实的 audit_log 表。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.iam.permissions import Level
from app.iam.ports import UserRecord
from app.knowledge import task_names
from app.knowledge.api import spaces
from app.knowledge.router import KNOWLEDGE_API_PREFIX
from app.model_hub.domain import UsagePurpose
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app, create_user, grant_kb
from tests.helpers.knowledge_fakes import usage_totals
from tests.helpers.knowledge_spaces_support import (
    NEW_SPACE,
    OLD_SPACE,
    OTHER_SPACE,
    FakeEvaluator,
    SpacesHarness,
    base_state,
    seed_served_library,
    spaces_hub,
    vector_count,
    write_document,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

ACTION = "knowledge.space_migration."
BACKFILL_COST = 0.42


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    app = build_knowledge_app(
        spaces.router, pg_session_factory, settings=test_settings, model_hub=spaces_hub()
    )
    try:
        yield app
    finally:
        await app.aclose()


@pytest.fixture
def worker(kapp: KnowledgeTestApp) -> SpacesHarness:
    """worker 一侧和接口共用模型中心与队列：接口投递的任务由它执行。"""
    return SpacesHarness(kapp.factory, kapp.settings, kapp.model_hub, queue=kapp.queue)


@pytest.fixture
async def owner(kapp: KnowledgeTestApp) -> UserRecord:
    return await create_user(kapp.factory, "owner")


def url(kb_id: uuid.UUID | str, *parts: object) -> str:
    return "/".join([KNOWLEDGE_API_PREFIX, str(kb_id), "space-migrations", *map(str, parts)])


async def library(kapp: KnowledgeTestApp, owner: UserRecord) -> uuid.UUID:
    return await seed_served_library(kapp.factory, kapp.model_hub, owner_id=owner.id)


async def start(client: httpx.AsyncClient, kb_id: uuid.UUID, **body: Any) -> dict[str, Any]:
    response = await client.post(url(kb_id), json={"target_space_id": NEW_SPACE, **body})
    assert response.status_code == HTTPStatus.ACCEPTED, response.text
    return dict(response.json())


async def audit_rows(factory: Factory, kb_id: uuid.UUID) -> list[AuditLogTable]:
    async with factory() as session:
        stmt = (
            select(AuditLogTable)
            .where(AuditLogTable.resource_id == str(kb_id), AuditLogTable.action.startswith(ACTION))
            .order_by(AuditLogTable.at)
        )
        return list((await session.execute(stmt)).scalars())


def assert_problem(response: httpx.Response, status: HTTPStatus, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == code


async def test_migration_lifecycle(
    kapp: KnowledgeTestApp, worker: SpacesHarness, owner: UserRecord
) -> None:
    client = await kapp.login(owner)
    kb_id = await library(kapp, owner)

    started = await start(client, kb_id)
    migration_id = started["id"]
    assert started["status"] == "preparing" and started["kb_id"] == str(kb_id)
    assert (started["from_space_id"], started["to_space_id"]) == (OLD_SPACE, NEW_SPACE)
    assert started["created_by"] == owner.id
    assert "lease_token" not in started and "cursor_chunk_id" not in started
    assert kapp.queue.names() == [task_names.EMBED_BACKFILL_BATCH]
    assert (await base_state(kapp.factory, kb_id)).pending_space_id == NEW_SPACE

    assert started["backfill_started_at"] is None and started["cost_cny"] is None
    await worker.drive()
    kapp.model_hub.usage.totals = usage_totals(cost_cny=BACKFILL_COST, calls=1)
    detail = await client.get(url(kb_id, migration_id))
    assert detail.status_code == HTTPStatus.OK
    assert detail.json()["status"] == "ready" and detail.json()["done_chunks"] == 6
    # 回填开始时间由认领写入；不在回填中不给速率；花费按这个库、space_backfill 汇总
    assert detail.json()["backfill_started_at"] is not None
    assert (detail.json()["rate_per_minute"], detail.json()["eta_seconds"]) == (None, None)
    assert detail.json()["cost_cny"] == BACKFILL_COST
    query = kapp.model_hub.usage.queries[-1]
    assert (query.kb_id, query.purpose) == (str(kb_id), UsagePurpose.SPACE_BACKFILL.value)
    assert query.since == datetime.fromisoformat(detail.json()["created_at"])

    switched = await client.post(url(kb_id, migration_id, "switch"))
    assert switched.status_code == HTTPStatus.OK, switched.text
    assert switched.json()["status"] == "switched"
    assert switched.json()["switched_by"] == owner.id
    assert (await base_state(kapp.factory, kb_id)).space_id == NEW_SPACE

    rolled = await client.post(url(kb_id, migration_id, "rollback"))
    assert rolled.status_code == HTTPStatus.OK and rolled.json()["status"] == "rolled_back"
    retired = await client.post(url(kb_id, migration_id, "retire"))
    assert retired.status_code == HTTPStatus.OK and retired.json()["status"] == "retired"
    assert kapp.queue.names() == [task_names.PURGE_SPACE_VECTORS]
    await worker.drive()
    assert await vector_count(kapp.factory, kb_id, NEW_SPACE) == 0
    state = await base_state(kapp.factory, kb_id)
    assert (state.space_id, state.pending_space_id, state.previous_space_id) == (
        OLD_SPACE,
        None,
        None,
    )

    rows = await audit_rows(kapp.factory, kb_id)
    assert [row.action.removeprefix(ACTION) for row in rows] == [
        "start",
        "switch",
        "rollback",
        "retire",
    ]
    assert {row.outcome for row in rows} == {"success"}
    assert {row.actor_id for row in rows} == {owner.id}
    assert {row.resource_type for row in rows} == {"knowledge_base"}
    assert {row.resource_name for row in rows} == {"产品手册"}
    assert all(row.summary["migration_id"] == migration_id for row in rows)
    assert rows[1].summary["forced"] is False
    assert rows[3].summary["purged_space_id"] == NEW_SPACE


async def test_start_rejections_are_audited(kapp: KnowledgeTestApp, owner: UserRecord) -> None:
    client = await kapp.login(owner)
    kb_id = await library(kapp, owner)

    same = await client.post(url(kb_id), json={"target_space_id": OLD_SPACE})
    assert_problem(same, HTTPStatus.CONFLICT, "SPACE_SAME_AS_CURRENT")
    unknown = await client.post(url(kb_id), json={"target_space_id": 99})
    assert_problem(unknown, HTTPStatus.BAD_REQUEST, "EMBEDDING_SPACE_NOT_FOUND")
    invalid = await client.post(url(kb_id), json={"target_space_id": 0})
    assert invalid.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    await start(client, kb_id)
    again = await client.post(url(kb_id), json={"target_space_id": OTHER_SPACE})
    assert_problem(again, HTTPStatus.CONFLICT, "SPACE_MIGRATION_ACTIVE")

    rows = await audit_rows(kapp.factory, kb_id)
    failures = [(row.action, row.error_code) for row in rows if row.outcome == "failure"]
    assert failures == [
        (ACTION + "start", "SPACE_SAME_AS_CURRENT"),
        (ACTION + "start", "EMBEDDING_SPACE_NOT_FOUND"),
        (ACTION + "start", "SPACE_MIGRATION_ACTIVE"),
    ]
    state = await base_state(kapp.factory, kb_id)
    assert state.pending_space_id == NEW_SPACE  # 被拒的那次没有改写集合


async def test_forced_switch_needs_reason(
    kapp: KnowledgeTestApp, worker: SpacesHarness, owner: UserRecord
) -> None:
    client = await kapp.login(owner)
    kb_id = await library(kapp, owner)
    migration_id = (await start(client, kb_id))["id"]
    await worker.drive(evaluator=FakeEvaluator(new_recall=0.5))
    assert (await client.get(url(kb_id, migration_id))).json()["eval_passed"] is False

    bare = await client.post(url(kb_id, migration_id, "switch"))
    assert_problem(bare, HTTPStatus.CONFLICT, "EVAL_FORCE_REASON_REQUIRED")
    short = await client.post(url(kb_id, migration_id, "switch"), json={"force_reason": "急"})
    assert short.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    reason = "新模型对长文档更稳，评测集偏短"
    forced = await client.post(url(kb_id, migration_id, "switch"), json={"force_reason": reason})

    assert forced.status_code == HTTPStatus.OK, forced.text
    assert forced.json()["force_reason"] == reason
    rows = await audit_rows(kapp.factory, kb_id)
    switch_rows = [row for row in rows if row.action == ACTION + "switch"]
    assert [(row.outcome, row.error_code) for row in switch_rows] == [
        ("failure", "EVAL_FORCE_REASON_REQUIRED"),
        ("success", None),
    ]
    summary = switch_rows[-1].summary
    assert summary["forced"] is True and summary["force_reason"] == reason
    assert summary["eval"]["new"]["recall_at_5"] == 0.5
    assert summary["eval"]["old"]["recall_at_5"] == 0.8


async def test_switch_with_gap_rewinds_and_commits(
    kapp: KnowledgeTestApp, worker: SpacesHarness, owner: UserRecord
) -> None:
    client = await kapp.login(owner)
    kb_id = await library(kapp, owner)
    migration_id = (await start(client, kb_id))["id"]
    await worker.drive()
    await write_document(
        kapp.factory, kapp.model_hub, kb_id, ["漏写的一段"], only_spaces=[OLD_SPACE]
    )

    response = await client.post(url(kb_id, migration_id, "switch"))

    assert_problem(response, HTTPStatus.CONFLICT, "SPACE_MIGRATION_INCOMPLETE")
    detail = (await client.get(url(kb_id, migration_id))).json()
    assert detail["status"] == "backfilling"  # 409 照常提交了状态变化
    assert (await base_state(kapp.factory, kb_id)).space_id == OLD_SPACE
    assert kapp.queue.names() == [task_names.EMBED_BACKFILL_BATCH]
    rows = await audit_rows(kapp.factory, kb_id)
    assert (rows[-1].action, rows[-1].outcome, rows[-1].error_code) == (
        ACTION + "switch",
        "failure",
        "SPACE_MIGRATION_INCOMPLETE",
    )

    await worker.drive()
    retried = await client.post(url(kb_id, migration_id, "switch"))
    assert retried.status_code == HTTPStatus.OK, retried.text
    assert (await base_state(kapp.factory, kb_id)).space_id == NEW_SPACE


async def test_cancel_then_start_again(
    kapp: KnowledgeTestApp, worker: SpacesHarness, owner: UserRecord
) -> None:
    client = await kapp.login(owner)
    kb_id = await library(kapp, owner)
    migration_id = (await start(client, kb_id))["id"]
    await worker.drive()

    canceled = await client.post(url(kb_id, migration_id, "cancel"))

    assert canceled.status_code == HTTPStatus.OK and canceled.json()["status"] == "canceled"
    assert (await base_state(kapp.factory, kb_id)).pending_space_id is None
    await worker.drive()
    assert await vector_count(kapp.factory, kb_id, NEW_SPACE) == 0
    restarted = await client.post(url(kb_id), json={"target_space_id": OTHER_SPACE})
    assert restarted.status_code == HTTPStatus.ACCEPTED, restarted.text


async def test_illegal_actions_are_409(kapp: KnowledgeTestApp, owner: UserRecord) -> None:
    client = await kapp.login(owner)
    kb_id = await library(kapp, owner)
    migration_id = (await start(client, kb_id))["id"]
    for action in ("switch", "rollback", "retire", "retry"):
        response = await client.post(url(kb_id, migration_id, action))
        assert_problem(response, HTTPStatus.CONFLICT, "SPACE_MIGRATION_STATE")
    assert (await client.get(url(kb_id, migration_id))).json()["status"] == "preparing"


@pytest.mark.security
async def test_migration_ids_do_not_cross_knowledge_bases(
    kapp: KnowledgeTestApp, owner: UserRecord
) -> None:
    """路径里的库过了守卫，迁移 id 却属于另一个库：一律 404，不能借道操作别人的库。"""
    client = await kapp.login(owner)
    victim_owner = await create_user(kapp.factory, "victim")
    victim = await seed_served_library(kapp.factory, kapp.model_hub, owner_id=victim_owner.id)
    victim_client = await kapp.login(victim_owner)
    foreign_id = (await start(victim_client, victim))["id"]
    mine = await library(kapp, owner)

    for method, path in [
        ("GET", url(mine, foreign_id)),
        ("POST", url(mine, foreign_id, "switch")),
        ("POST", url(mine, foreign_id, "cancel")),
        ("POST", url(mine, foreign_id, "retry")),
        ("GET", url(mine, "not-a-uuid")),
        ("POST", url(mine, uuid.uuid4(), "rollback")),
    ]:
        response = await client.request(method, path)
        assert_problem(response, HTTPStatus.NOT_FOUND, "SPACE_MIGRATION_NOT_FOUND")
    # 对方的库对我不可见：404 而不是 403
    hidden = await client.get(url(victim, foreign_id))
    assert_problem(hidden, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
    listed = (await client.get(url(mine))).json()
    assert listed["items"] == [] and listed["total"] == 0
    detail = (await victim_client.get(url(victim, foreign_id))).json()
    assert detail["status"] == "preparing"


@pytest.mark.security
async def test_viewer_reads_editor_operates(kapp: KnowledgeTestApp, owner: UserRecord) -> None:
    kb_id = await library(kapp, owner)
    viewer = await create_user(kapp.factory, "viewer")
    editor = await create_user(kapp.factory, "editor")
    await grant_kb(kapp.factory, str(kb_id), viewer, Level.VIEW)
    await grant_kb(kapp.factory, str(kb_id), editor, Level.EDIT)
    viewer_client, editor_client = await kapp.login(viewer), await kapp.login(editor)

    denied = await viewer_client.post(url(kb_id), json={"target_space_id": NEW_SPACE})
    assert_problem(denied, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    started = await start(editor_client, kb_id)
    assert started["created_by"] == editor.id
    listed = await viewer_client.get(url(kb_id))
    assert listed.status_code == HTTPStatus.OK and listed.json()["total"] == 1
    cancel = await viewer_client.post(url(kb_id, started["id"], "cancel"))
    assert_problem(cancel, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")


async def test_list_pages_newest_first(kapp: KnowledgeTestApp, owner: UserRecord) -> None:
    client = await kapp.login(owner)
    kb_id = await library(kapp, owner)
    ids = []
    for space in (NEW_SPACE, OTHER_SPACE, NEW_SPACE):
        migration_id = (await start(client, kb_id, target_space_id=space))["id"]
        ids.append(migration_id)
        if len(ids) < 3:
            await client.post(url(kb_id, migration_id, "cancel"))

    kapp.model_hub.usage.totals = usage_totals(cost_cny=BACKFILL_COST)
    first = (await client.get(url(kb_id), params={"limit": 2})).json()
    assert [item["id"] for item in first["items"]] == ids[:0:-1]
    assert first["has_more"] is True and first["total"] == 3
    # 列表只给未结束的那一条花费，一次查询；已取消的花费在详情里看
    assert [item["cost_cny"] for item in first["items"]] == [BACKFILL_COST, None]
    assert len(kapp.model_hub.usage.queries) == 1
    second = (
        await client.get(url(kb_id), params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert [item["id"] for item in second["items"]] == ids[:1]
    assert second["has_more"] is False and second["next_cursor"] is None

    bad = await client.get(url(kb_id), params={"cursor": "garbage"})
    assert_problem(bad, HTTPStatus.BAD_REQUEST, "INVALID_CURSOR")
    too_many = await client.get(url(kb_id), params={"limit": 101})
    assert too_many.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
