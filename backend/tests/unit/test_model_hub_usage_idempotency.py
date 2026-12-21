"""计量幂等：文档解析作业的完成计量按上游作业号只记一次。

场景是轮询到终态后、新句柄落库前进程崩溃，重启后拿提交时的旧句柄再轮询。
内存存储按幂等键去重，与 SQL 仓储的 ON CONFLICT DO NOTHING 语义一致；真实库见
tests/integration/test_model_hub_usage_idempotency_pg.py。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy.dialects import postgresql

from app.model_hub.doc_jobs import completion_usage_key
from app.model_hub.domain import (
    AsyncJobStatus,
    AttributionContext,
    DocumentParseJobRequest,
    UsageLogRecord,
)
from app.model_hub.repo import SqlAlchemyModelHubRepository
from tests.helpers.model_hub_doc_jobs_baidu import (
    PADDLE,
    PAGE_PRICE_CNY,
    PDF_BYTES,
    TASK_ID,
    ScriptedBaidu,
    build_baidu_env,
    reply,
    submit_body,
    success_query_body,
)

pytestmark = pytest.mark.unit

PAGES = 3
MAX_KEY_LENGTH = 128


def _request(target: str) -> DocumentParseJobRequest:
    return DocumentParseJobRequest(
        model_or_route=target,
        file_bytes=PDF_BYTES,
        filename="a.pdf",
        attribution=AttributionContext(),
    )


async def test_stale_handle_repoll_after_crash_is_billed_once() -> None:
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(success_query_body(PAGES)), reply(success_query_body(PAGES)))
    env = await build_baidu_env(httpx.MockTransport(fake))

    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    first = await env.svc.poll_document_parse_job(handle)
    # first.handle 没来得及保存：重启后仍用提交时的句柄（状态还是进行中）
    again = await env.svc.poll_document_parse_job(handle)

    assert again.handle.status == AsyncJobStatus.SUCCEEDED
    assert again.handle.cost_cny == first.handle.cost_cny == pytest.approx(PAGES * PAGE_PRICE_CNY)
    assert again.blocks == first.blocks
    [usage] = env.store.usage_logs
    assert usage.idempotency_key == completion_usage_key(
        handle.provider_id, handle.model_id, TASK_ID
    )


async def test_failed_terminal_repoll_with_stale_handle_is_billed_once() -> None:
    fake = ScriptedBaidu(result_body=b"not json")
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(success_query_body(PAGES)), reply(success_query_body(PAGES)))
    env = await build_baidu_env(httpx.MockTransport(fake))

    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    for _ in range(2):
        failed = await env.svc.poll_document_parse_job(handle)
        assert failed.handle.status == AsyncJobStatus.FAILED
    [usage] = env.store.usage_logs
    assert (usage.status, usage.unit_quantity) == ("error", PAGES)


def test_completion_usage_key_is_scoped_and_bounded() -> None:
    base = completion_usage_key("prv_1", "mdl_1", TASK_ID)
    assert base == completion_usage_key("prv_1", "mdl_1", TASK_ID)
    others = {
        completion_usage_key("prv_2", "mdl_1", TASK_ID),
        completion_usage_key("prv_1", "mdl_2", TASK_ID),
        completion_usage_key("prv_1", "mdl_1", "task-other"),
    }
    assert base not in others
    assert len(others) == 3
    # 用冒号直接拼会撞成同一个串（prv_1:mdl_1:x:y）
    assert completion_usage_key("prv_1", "mdl_1", "x:y") != completion_usage_key(
        "prv_1", "mdl_1:x", "y"
    )
    long_key = completion_usage_key("p" * 64, "m" * 64, "t" * 1000)
    assert len(long_key) <= MAX_KEY_LENGTH
    assert TASK_ID not in base


def _repo_with_tx() -> tuple[SqlAlchemyModelHubRepository, AsyncMock]:
    tx_session = AsyncMock()
    tx_session.add = MagicMock()

    class _TxCtx:
        async def __aenter__(self) -> AsyncMock:
            return tx_session

        async def __aexit__(self, *args: object) -> None:
            return None

    repo = SqlAlchemyModelHubRepository(AsyncMock(), session_factory=lambda: _TxCtx())
    return repo, tx_session


async def test_repo_writes_keyed_usage_with_on_conflict_do_nothing() -> None:
    repo, tx = _repo_with_tx()
    await repo.record_usage(
        UsageLogRecord(
            provider_id="prv_1",
            model_id="mdl_1",
            credential_id=None,
            category="ocr_doc",
            usage_metrics={"pages": 3.0},
            idempotency_key="doc_parse_job:abc",
        )
    )
    assert tx.add.call_count == 0
    [call] = tx.execute.call_args_list
    sql = str(call.args[0].compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT (idempotency_key) WHERE idempotency_key IS NOT NULL DO NOTHING" in sql
    assert tx.commit.await_count == 1


async def test_repo_keeps_plain_insert_for_unkeyed_usage() -> None:
    repo, tx = _repo_with_tx()
    await repo.record_usage(
        UsageLogRecord(provider_id="prv_1", model_id="mdl_1", credential_id=None, category="llm")
    )
    assert tx.add.call_count == 1
    assert tx.execute.call_count == 0
    row = tx.add.call_args.args[0]
    assert row.idempotency_key is None
