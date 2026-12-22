"""评测集与评测作业接口（真实 PostgreSQL）。

- 评测集：增删改查、期望段落校验、失效标记、翻页、审计；
- 评测作业：提交返回 202 并投递任务、同库只有一个未结束的作业、worker 执行后可查报告、
  列表倒序、详情按库隔离、只留最近的已结束作业、投递失败照常受理。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge import task_names
from app.knowledge.enums import DocumentStatus, KnowledgeBaseStatus
from app.knowledge.eval_runs import EvalRunOutcome, execute_eval_run
from app.knowledge.eval_service import EVAL_RUN_KEEP, MAX_EVAL_CASES
from app.knowledge.schemas.eval import MAX_EXPECTED_PARAGRAPHS, EvalRunStatus
from app.knowledge.tables import DocumentTable, EvalCaseTable, KnowledgeBaseTable
from app.knowledge.text import paragraph_sha
from tests.helpers.knowledge_app import KnowledgeTestApp
from tests.helpers.knowledge_bases_support import audit_rows, load_kb
from tests.helpers.knowledge_eval_support import (
    insert_run,
    load_run,
    run_ids_of,
    set_run,
    worker_context,
)
from tests.helpers.knowledge_fakes import SentTask
from tests.helpers.knowledge_retrieval_app import Library, build_k3_app, open_library
from tests.helpers.knowledge_retrieval_corpus import MANUAL, add_document

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]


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


def case_body(question: str, paragraph_ids: Sequence[uuid.UUID]) -> dict[str, Any]:
    return {"question": question, "expected_paragraph_ids": [str(pid) for pid in paragraph_ids]}


async def create_case(library: Library, index: int) -> dict[str, Any]:
    response = await library.editor_client.post(
        library.url("eval-cases"), json=case_body(MANUAL[index], [library.doc.paragraph_ids[index]])
    )
    assert response.status_code == HTTPStatus.CREATED, response.text
    return dict(response.json())


async def mark_document_deleting(factory: Factory, document_id: uuid.UUID) -> None:
    async with factory() as session:
        stmt = (
            update(DocumentTable)
            .where(DocumentTable.id == document_id)
            .values(status=DocumentStatus.DELETING.value)
        )
        await session.execute(stmt)
        await session.commit()


def assert_problem(response: httpx.Response, status: HTTPStatus, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["code"] == code


async def test_case_crud_stores_shas_and_audits(kapp: KnowledgeTestApp, library: Library) -> None:
    doc = library.doc
    created = await create_case(library, 0)
    assert created["expected_paragraph_ids"] == [str(doc.paragraph_ids[0])]
    assert (created["stale_paragraph_ids"], created["created_by"]) == ([], library.editor.id)
    async with kapp.factory() as session:
        row = await session.get(EvalCaseTable, uuid.UUID(created["id"]))
        assert row is not None
        assert row.expected_paragraph_shas == [paragraph_sha(MANUAL[0])]

    case_url = library.url("eval-cases", created["id"])
    # 重复的段落 id 只存一个
    pids = [doc.paragraph_ids[1], doc.paragraph_ids[1], doc.paragraph_ids[2]]
    updated = await library.editor_client.put(case_url, json=case_body("新问题", pids))
    assert updated.status_code == HTTPStatus.OK, updated.text
    assert updated.json()["question"] == "新问题"
    assert updated.json()["expected_paragraph_ids"] == [str(pid) for pid in pids[1:]]

    listed = await library.viewer_client.get(library.url("eval-cases"))
    assert listed.status_code == HTTPStatus.OK
    assert [item["id"] for item in listed.json()["items"]] == [created["id"]]

    deleted = await library.editor_client.delete(case_url)
    assert deleted.status_code == HTTPStatus.NO_CONTENT
    again = await library.editor_client.delete(case_url)
    assert_problem(again, HTTPStatus.NOT_FOUND, "EVAL_CASE_NOT_FOUND")

    for action in ("create", "update", "delete"):
        [row] = await audit_rows(kapp.factory, f"knowledge.eval_case.{action}")
        assert (row.category, row.resource_type) == ("knowledge", "knowledge_base")
        assert (row.resource_id, row.resource_name, row.actor_id) == (
            str(library.kb_id),
            "产品手册",
            library.editor.id,
        )
        assert row.summary["case_id"] == created["id"]
        assert MANUAL[0] not in str(row.summary) and "新问题" not in str(row.summary)


async def test_expected_paragraphs_must_be_serving_paragraphs_of_this_kb(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    other = await open_library(kapp, name="差旅制度")
    deleting = await add_document(kapp.factory, kapp.model_hub, library.kb_id, ("报销需要发票",))
    await mark_document_deleting(kapp.factory, deleting.document_id)
    url = library.url("eval-cases")
    for foreign in (other.doc.paragraph_ids[0], uuid.uuid4(), deleting.paragraph_ids[0]):
        pids = [library.doc.paragraph_ids[0], foreign]
        response = await library.editor_client.post(url, json=case_body("问题", pids))
        assert_problem(response, HTTPStatus.BAD_REQUEST, "EVAL_PARAGRAPH_INVALID")
    too_many = [uuid.uuid4() for _ in range(MAX_EXPECTED_PARAGRAPHS + 1)]
    for body in (case_body("问题", []), case_body("问题", too_many), case_body("", [uuid.uuid4()])):
        response = await library.editor_client.post(url, json=body)
        assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, body
    assert await audit_rows(kapp.factory, "knowledge.eval_case.create") == []


async def test_list_paginates_and_flags_stale_paragraphs(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    created = [await create_case(library, index) for index in range(3)]
    url = library.url("eval-cases")
    first = (await library.viewer_client.get(url, params={"limit": 2})).json()
    assert [item["id"] for item in first["items"]] == [created[2]["id"], created[1]["id"]]
    assert (first["has_more"], first["total"]) == (True, len(created))
    second = (
        await library.viewer_client.get(url, params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert [item["id"] for item in second["items"]] == [created[0]["id"]]
    assert (second["has_more"], second["next_cursor"]) == (False, None)
    bad = await library.viewer_client.get(url, params={"cursor": "garbage"})
    assert_problem(bad, HTTPStatus.BAD_REQUEST, "INVALID_CURSOR")

    await mark_document_deleting(kapp.factory, library.doc.document_id)
    items = (await library.viewer_client.get(url)).json()["items"]
    assert all(item["stale_paragraph_ids"] == item["expected_paragraph_ids"] for item in items)

    # 改用例时原有的段落沿用存下的 sha，不要求还在服务；新加的段落要在服务
    target = created[0]
    stale_ids = [uuid.UUID(pid) for pid in target["expected_paragraph_ids"]]
    case_url = library.url("eval-cases", target["id"])
    kept = await library.editor_client.put(case_url, json=case_body("改个问题", stale_ids))
    assert kept.status_code == HTTPStatus.OK, kept.text
    assert kept.json()["stale_paragraph_ids"] == target["expected_paragraph_ids"]
    added = await library.editor_client.put(
        case_url, json=case_body("改个问题", [*stale_ids, library.doc.paragraph_ids[4]])
    )
    assert_problem(added, HTTPStatus.BAD_REQUEST, "EVAL_PARAGRAPH_INVALID")


async def test_case_ids_are_scoped_to_their_kb(kapp: KnowledgeTestApp, library: Library) -> None:
    created = await create_case(library, 0)
    other = await open_library(kapp, name="差旅制度")
    body = case_body("问题", [other.doc.paragraph_ids[0]])
    for case_id in (created["id"], "not-a-uuid"):
        url = other.url("eval-cases", case_id)
        assert_problem(
            await other.editor_client.put(url, json=body),
            HTTPStatus.NOT_FOUND,
            "EVAL_CASE_NOT_FOUND",
        )
        assert_problem(
            await other.editor_client.delete(url), HTTPStatus.NOT_FOUND, "EVAL_CASE_NOT_FOUND"
        )


# ---------------------------------------------------------------- 评测作业


def stored_report(recall: float) -> dict[str, Any]:
    """直接写进作业行的成功报告（不经过 worker）。"""
    metrics = {"recall_at_5": recall, "mrr": recall, "vector_recall_at_5": recall}
    return {
        "space_id": 1,
        "case_count": 1,
        "evaluated_count": 1,
        **metrics,
        "stale_case_ids": [],
        "per_case": [],
        "ran_at": "2026-12-01T00:00:00+00:00",
        "ran_by": "u_seed",
    }


async def test_eval_run_is_queued_then_executed_by_worker(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    for index in range(len(MANUAL)):
        await create_case(library, index)
    before = await load_kb(kapp.factory, library.kb_id)
    assert before is not None

    response = await library.editor_client.post(
        library.url("eval-runs"), json={"options": {"rerank": False}}
    )
    assert response.status_code == HTTPStatus.ACCEPTED, response.text
    queued = response.json()
    assert (queued["status"], queued["attempts"], queued["error_code"]) == ("queued", 0, None)
    assert (queued["metrics"], queued["report"], queued["started_at"]) == (None, None, None)
    assert queued["options"]["rerank"] is False
    assert queued["requested_by"] == library.editor.id
    assert kapp.queue.take() == [SentTask(task_names.RUN_EVAL_JOB, (queued["id"],), None)]
    [audit] = await audit_rows(kapp.factory, "knowledge.eval.run")
    assert audit.summary == {"run_id": queued["id"], "case_count": len(MANUAL)}
    assert (audit.resource_id, audit.actor_id) == (str(library.kb_id), library.editor.id)

    ctx = worker_context(kapp.factory, kapp.settings, kapp.model_hub, kapp.queue)
    assert await execute_eval_run(ctx, uuid.UUID(queued["id"])) is EvalRunOutcome.SUCCEEDED

    detail = await library.viewer_client.get(library.url("eval-runs", queued["id"]))
    assert detail.status_code == HTTPStatus.OK, detail.text
    run = detail.json()
    assert (run["status"], run["attempts"]) == ("succeeded", 1)
    assert run["started_at"] is not None and run["finished_at"] is not None
    report = run["report"]
    assert (report["case_count"], report["evaluated_count"]) == (len(MANUAL), len(MANUAL))
    assert report["recall_at_5"] == pytest.approx(1.0)
    assert report["mrr"] == pytest.approx(1.0)
    assert len(report["per_case"]) == len(MANUAL)
    assert report["ran_by"] == library.editor.id
    assert run["metrics"] == {key: report[key] for key in run["metrics"]}

    after = await load_kb(kapp.factory, library.kb_id)
    assert after is not None and after.last_eval is not None
    assert after.last_eval["recall_at_5"] == report["recall_at_5"]
    assert after.last_eval["ran_by"] == library.editor.id
    ran_at = datetime.fromisoformat(after.last_eval["ran_at"])
    assert ran_at == datetime.fromisoformat(report["ran_at"])
    # 评测不算改知识库设置：版本号和更新时间都不变
    assert (after.version, after.updated_at) == (before.version, before.updated_at)


async def test_only_one_unfinished_run_per_kb(kapp: KnowledgeTestApp, library: Library) -> None:
    await create_case(library, 0)
    url = library.url("eval-runs")
    first = await library.editor_client.post(url)
    assert first.status_code == HTTPStatus.ACCEPTED, first.text
    run_id = first.json()["id"]

    again = await library.editor_client.post(url)
    assert_problem(again, HTTPStatus.CONFLICT, "EVAL_RUN_ACTIVE")
    assert run_id in again.json()["detail"]
    assert len(await audit_rows(kapp.factory, "knowledge.eval.run")) == 1
    assert len(kapp.queue.take()) == 1

    # 上一个作业结束之后可以再提交
    await set_run(kapp.factory, uuid.UUID(run_id), status=EvalRunStatus.FAILED.value)
    third = await library.editor_client.post(url)
    assert third.status_code == HTTPStatus.ACCEPTED, third.text


async def test_submit_needs_cases_and_a_live_kb(kapp: KnowledgeTestApp, library: Library) -> None:
    url = library.url("eval-runs")
    assert_problem(await library.editor_client.post(url), HTTPStatus.CONFLICT, "EVAL_CASES_EMPTY")
    await create_case(library, 0)
    async with kapp.factory() as session:
        stmt = (
            update(KnowledgeBaseTable)
            .where(KnowledgeBaseTable.id == library.kb_id)
            .values(status=KnowledgeBaseStatus.DELETING.value)
        )
        await session.execute(stmt)
        await session.commit()
    # 删除中的库，守卫按不存在处理；过了守卫才开始删除的由服务层报 409（见服务测试）
    gone = await library.editor_client.post(url)
    assert gone.status_code == HTTPStatus.NOT_FOUND, gone.text
    assert await run_ids_of(kapp.factory, library.kb_id) == set()
    assert kapp.queue.sent == []
    assert await audit_rows(kapp.factory, "knowledge.eval.run") == []


async def test_viewer_can_read_runs_but_not_submit(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    await create_case(library, 0)
    url = library.url("eval-runs")
    denied = await library.viewer_client.post(url)
    assert denied.status_code == HTTPStatus.FORBIDDEN, denied.text
    created = (await library.editor_client.post(url)).json()

    listed = await library.viewer_client.get(url)
    assert listed.status_code == HTTPStatus.OK, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [created["id"]]
    detail = await library.viewer_client.get(library.url("eval-runs", created["id"]))
    assert detail.status_code == HTTPStatus.OK, detail.text
    assert detail.json()["id"] == created["id"]


async def test_runs_list_newest_first_and_detail_is_scoped(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    base = datetime(2026, 12, 1, tzinfo=UTC)
    oldest = await insert_run(
        kapp.factory,
        library.kb_id,
        status=EvalRunStatus.SUCCEEDED,
        attempts=1,
        report=stored_report(0.5),
        created_at=base,
    )
    failed = await insert_run(
        kapp.factory,
        library.kb_id,
        status=EvalRunStatus.FAILED,
        attempts=3,
        error_code="EVAL_FAILED",
        created_at=base + timedelta(minutes=1),
    )
    latest = await insert_run(
        kapp.factory,
        library.kb_id,
        status=EvalRunStatus.SUCCEEDED,
        attempts=1,
        report=stored_report(1.0),
        created_at=base + timedelta(minutes=2),
    )
    url = library.url("eval-runs")

    first = (await library.viewer_client.get(url, params={"limit": 2})).json()
    assert [item["id"] for item in first["items"]] == [str(latest), str(failed)]
    assert (first["has_more"], first["total"]) == (True, 3)
    newest, broken = first["items"]
    assert newest["metrics"]["recall_at_5"] == 1.0
    # 列表不带完整报告；参数在列表上也有（knowledge-admin-v2.md 第 3.6 节），没带参数时为空
    assert "report" not in newest and newest["options"] is None
    assert (broken["metrics"], broken["error_code"]) == (None, "EVAL_FAILED")
    second = (
        await library.viewer_client.get(url, params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert [item["id"] for item in second["items"]] == [str(oldest)]
    assert (second["has_more"], second["next_cursor"]) == (False, None)
    bad = await library.viewer_client.get(url, params={"cursor": "garbage"})
    assert_problem(bad, HTTPStatus.BAD_REQUEST, "INVALID_CURSOR")

    detail = (await library.viewer_client.get(library.url("eval-runs", str(failed)))).json()
    assert (detail["status"], detail["report"], detail["metrics"]) == ("failed", None, None)
    other = await open_library(kapp, name="差旅制度")
    for run_id in ("not-a-uuid", str(uuid.uuid4()), str(latest)):
        response = await other.viewer_client.get(other.url("eval-runs", run_id))
        assert_problem(response, HTTPStatus.NOT_FOUND, "EVAL_RUN_NOT_FOUND")


async def test_submit_keeps_only_recent_finished_runs(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    await create_case(library, 0)
    base = datetime(2026, 12, 1, tzinfo=UTC)
    finished = [
        await insert_run(
            kapp.factory,
            library.kb_id,
            status=EvalRunStatus.FAILED,
            attempts=3,
            error_code="EVAL_FAILED",
            created_at=base + timedelta(minutes=index),
        )
        for index in range(EVAL_RUN_KEEP + 5)
    ]
    response = await library.editor_client.post(library.url("eval-runs"))
    assert response.status_code == HTTPStatus.ACCEPTED, response.text

    remaining = await run_ids_of(kapp.factory, library.kb_id)
    assert remaining == {*finished[-EVAL_RUN_KEEP:], uuid.UUID(response.json()["id"])}


async def test_submit_succeeds_when_dispatch_fails(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    """投递失败不报错：作业行已经提交，由巡检补投。"""
    await create_case(library, 0)
    kapp.queue.fail = True
    response = await library.editor_client.post(library.url("eval-runs"))
    assert response.status_code == HTTPStatus.ACCEPTED, response.text
    run = await load_run(kapp.factory, uuid.UUID(response.json()["id"]))
    assert run.status == EvalRunStatus.QUEUED
    assert kapp.queue.sent == []


async def test_case_count_is_capped(kapp: KnowledgeTestApp, library: Library) -> None:
    pid, sha = library.doc.paragraph_ids[0], paragraph_sha(MANUAL[0])
    async with kapp.factory() as session:
        session.add_all(
            EvalCaseTable(
                kb_id=library.kb_id,
                question=f"问题{index}",
                expected_paragraph_ids=[pid],
                expected_paragraph_shas=[sha],
                created_by="u_seed",
            )
            for index in range(MAX_EVAL_CASES)
        )
        await session.commit()
    response = await library.editor_client.post(
        library.url("eval-cases"), json=case_body("再来一条", [pid])
    )
    assert_problem(response, HTTPStatus.CONFLICT, "EVAL_CASES_LIMIT")
