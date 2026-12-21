"""入库阶段的租约（真实 PostgreSQL）：认领、续租、推进、放开、失败，
以及 run_claimed_stage 的重试与失败。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func

from app.core.config import Settings
from app.knowledge.enums import DocumentStage, DocumentStatus
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.stages import (
    ERROR_DETAIL_MAX_CHARS,
    MAX_STAGE_CLAIMS,
    StageClaim,
    StageFailure,
    TransientStageError,
    advance_stage,
    claim_stage,
    complete_document,
    fail_stage,
    lock_claim,
    release_lease,
    renew_lease,
    run_claimed_stage,
)
from app.knowledge.tables import DocumentTable
from tests.helpers.knowledge_ingest_support import (
    Factory,
    IngestHarness,
    age_rows,
    load_document,
    make_harness,
    seed_upload,
    update_rows,
)

pytestmark = pytest.mark.integration

LEASE = 300.0


@pytest.fixture
def harness(test_settings: Settings, pg_session_factory: Factory) -> IngestHarness:
    return make_harness(test_settings, pg_session_factory)


async def claim(
    factory: Factory, document_id: uuid.UUID, stage: DocumentStage
) -> StageClaim | None:
    async with factory() as session:
        result = await claim_stage(session, document_id, stage, lease_seconds=LEASE)
        await session.commit()
    return result


async def document(factory: Factory, document_id: uuid.UUID) -> DocumentTable:
    row = await load_document(factory, document_id)
    assert row is not None
    return row


async def test_claim_takes_lease_once(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello")
    first = await claim(harness.factory, document_id, DocumentStage.PARSE)
    assert first is not None
    assert first.attempts == 1
    row = await document(harness.factory, document_id)
    assert row.lease_token == first.token
    assert row.lease_until is not None
    # 租约还有效：重复投递的任务认领不到
    assert await claim(harness.factory, document_id, DocumentStage.PARSE) is None


async def test_claim_requires_stage_and_processing(harness: IngestHarness) -> None:
    kb_id, document_id = await seed_upload(harness, b"hello")
    assert await claim(harness.factory, document_id, DocumentStage.CHUNK) is None
    _, ready_id = await seed_upload(harness, b"ready", kb_id=kb_id, name="b.txt")
    await update_rows(harness.factory, DocumentTable, [ready_id], status=DocumentStatus.READY.value)
    assert await claim(harness.factory, ready_id, DocumentStage.PARSE) is None
    assert await claim(harness.factory, uuid.uuid4(), DocumentStage.PARSE) is None


async def test_expired_lease_moves_to_new_owner(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello")
    old = await claim(harness.factory, document_id, DocumentStage.PARSE)
    assert old is not None
    await age_rows(harness.factory, DocumentTable, [document_id], minutes=1, column="lease_until")
    new = await claim(harness.factory, document_id, DocumentStage.PARSE)
    assert new is not None
    assert new.attempts == 2
    async with harness.factory() as session:
        assert not await renew_lease(session, old, lease_seconds=LEASE)
        assert not await advance_stage(session, old, DocumentStage.CHUNK)
        assert not await fail_stage(session, old, DocumentErrorCode.PARSE_FAILED, "旧租约")
        assert not await lock_claim(session, old)
        assert await advance_stage(session, new, DocumentStage.CHUNK, values={"page_count": 3})
        await session.commit()
    row = await document(harness.factory, document_id)
    assert (row.stage, row.page_count, row.attempts) == (DocumentStage.CHUNK.value, 3, 0)
    assert row.lease_token is None and row.lease_until is None


async def test_advance_clears_previous_error(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(
        harness, b"hello", error_code=DocumentErrorCode.EMBED_FAILED.value, error_detail="上次失败"
    )
    held = await claim(harness.factory, document_id, DocumentStage.PARSE)
    assert held is not None
    async with harness.factory() as session:
        assert await advance_stage(session, held, DocumentStage.CHUNK)
        await session.commit()
    row = await document(harness.factory, document_id)
    assert row.error_code is None and row.error_detail is None


async def test_fail_keeps_stage_and_truncates_detail(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello")
    held = await claim(harness.factory, document_id, DocumentStage.PARSE)
    assert held is not None
    async with harness.factory() as session:
        assert await fail_stage(session, held, DocumentErrorCode.PARSE_FAILED, "错" * 2000)
        await session.commit()
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.FAILED.value
    assert row.stage == DocumentStage.PARSE.value
    assert row.error_code == DocumentErrorCode.PARSE_FAILED.value
    assert row.error_detail is not None and len(row.error_detail) == ERROR_DETAIL_MAX_CHARS
    assert (row.lease_token, row.lease_until, row.attempts) == (None, None, 0)


async def test_deleting_document_rejects_lease_writes(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello")
    held = await claim(harness.factory, document_id, DocumentStage.PARSE)
    assert held is not None
    await update_rows(
        harness.factory, DocumentTable, [document_id], status=DocumentStatus.DELETING.value
    )
    async with harness.factory() as session:
        assert not await renew_lease(session, held, lease_seconds=LEASE)
        assert not await advance_stage(session, held, DocumentStage.CHUNK)
        assert not await complete_document(session, held, active_version=1)
        assert not await fail_stage(session, held, DocumentErrorCode.PARSE_FAILED, "x")
        assert not await release_lease(session, held)
        await session.commit()
    assert (await document(harness.factory, document_id)).status == DocumentStatus.DELETING.value


async def test_release_lease_hold_and_attempts(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello")
    held = await claim(harness.factory, document_id, DocumentStage.PARSE)
    assert held is not None
    async with harness.factory() as session:
        assert await release_lease(session, held, hold_seconds=60)
        await session.commit()
    # 等待期内谁都认领不到
    assert await claim(harness.factory, document_id, DocumentStage.PARSE) is None
    await age_rows(harness.factory, DocumentTable, [document_id], minutes=2, column="lease_until")
    again = await claim(harness.factory, document_id, DocumentStage.PARSE)
    assert again is not None and again.attempts == 2
    async with harness.factory() as session:
        assert await release_lease(session, again, reset_attempts=True)
        await session.commit()
    fresh = await claim(harness.factory, document_id, DocumentStage.PARSE)
    assert fresh is not None and fresh.attempts == 1


async def test_renew_extends_lease(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello")
    async with harness.factory() as session:
        held = await claim_stage(session, document_id, DocumentStage.PARSE, lease_seconds=1)
        await session.commit()
    assert held is not None
    before = (await document(harness.factory, document_id)).lease_until
    async with harness.factory() as session:
        assert await renew_lease(session, held, lease_seconds=LEASE)
        await session.commit()
    after = (await document(harness.factory, document_id)).lease_until
    assert before is not None and after is not None and after > before


async def test_complete_document_switches_version(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(
        harness, b"hello", stage=DocumentStage.EMBED, build_version=1
    )
    held = await claim(harness.factory, document_id, DocumentStage.EMBED)
    assert held is not None
    async with harness.factory() as session:
        assert await complete_document(session, held, active_version=1)
        await session.commit()
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage, row.active_version, row.build_version) == (
        DocumentStatus.READY.value,
        None,
        1,
        None,
    )


# ---------------------------------------------------------------- run_claimed_stage


async def test_transient_errors_retry_until_exhausted(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello")
    calls: list[int] = []

    async def flaky(held: StageClaim) -> None:
        calls.append(held.attempts)
        raise TransientStageError(DocumentErrorCode.STORAGE_ERROR, "对象存储暂时不可用")

    for _ in range(3):
        with pytest.raises(TransientStageError):
            await run_claimed_stage(harness.ctx, document_id, DocumentStage.PARSE, flaky)
        row = await document(harness.factory, document_id)
        assert row.status == DocumentStatus.PROCESSING.value
        assert row.lease_token is None
    await run_claimed_stage(harness.ctx, document_id, DocumentStage.PARSE, flaky)
    assert calls == [1, 2, 3, 4]
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.FAILED.value
    assert row.error_code == DocumentErrorCode.STORAGE_ERROR.value
    assert row.error_detail == "对象存储暂时不可用，重试后仍失败"


async def test_stage_failure_fails_document(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello")

    async def broken(_held: StageClaim) -> None:
        raise StageFailure(DocumentErrorCode.ENCRYPTED_FILE, "文件有密码保护")

    await run_claimed_stage(harness.ctx, document_id, DocumentStage.PARSE, broken)
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage, row.error_code) == (
        DocumentStatus.FAILED.value,
        DocumentStage.PARSE.value,
        DocumentErrorCode.ENCRYPTED_FILE.value,
    )


async def test_repeated_crashes_fail_without_running(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello", stage=DocumentStage.EMBED)
    await update_rows(harness.factory, DocumentTable, [document_id], attempts=MAX_STAGE_CLAIMS)
    calls: list[StageClaim] = []

    async def work(held: StageClaim) -> None:
        calls.append(held)

    await run_claimed_stage(harness.ctx, document_id, DocumentStage.EMBED, work)
    assert calls == []
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.FAILED.value
    assert row.error_code == DocumentErrorCode.EMBED_FAILED.value


async def test_unclaimed_stage_skips_work(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello", stage=DocumentStage.CHUNK)
    calls: list[StageClaim] = []

    async def work(held: StageClaim) -> None:
        calls.append(held)

    await run_claimed_stage(harness.ctx, document_id, DocumentStage.PARSE, work)
    assert calls == []


async def test_unexpected_error_keeps_lease_for_reconcile(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello")

    async def crash(_held: StageClaim) -> None:
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        await run_claimed_stage(harness.ctx, document_id, DocumentStage.PARSE, crash)
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.PROCESSING.value
    assert row.lease_token is not None
    async with harness.factory() as session:
        now = (await session.execute(func.now().select())).scalar_one()
    assert row.lease_until is not None and row.lease_until > now
