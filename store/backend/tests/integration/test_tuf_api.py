"""仓库管理员看签名状态、立即重签（docs/design/store-v1.md 4.9）。任务用真的 Worker 跑。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update

from app.enums import JobKind, JobStatus, StaffRole, TufRole, VersionStatus
from app.ids import utcnow
from app.jobs.context import JobContext
from app.jobs.queue import enqueue
from app.jobs.tables import JobTable
from app.jobs.worker import Worker
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher, add_staff
from tests.support.audits import audit_rows
from tests.support.packages import function_package
from tests.support.signing import open_repository

pytestmark = pytest.mark.integration

NOTHING: Mapping[str, Any] = {
    "roles": [],
    "pending_changes": 0,
    "busy": False,
    "last_error": None,
}


@pytest.fixture
async def admin(api: StoreApi) -> httpx.AsyncClient:
    async with api.db() as session, session.begin():
        account = await add_staff(session, StaffRole.ADMIN)
    return await api.sign_in(account)


async def _status(admin: httpx.AsyncClient) -> dict[str, Any]:
    response = await admin.get("/admin/signing")
    assert response.status_code == 200, response.text
    status: dict[str, Any] = response.json()
    return status


async def _run_jobs(ctx: JobContext) -> None:
    """跑完现在到期的全部任务。"""
    worker = Worker(ctx)
    while await worker.run_once():
        pass


async def _make_failed_jobs_due(ctx: JobContext) -> None:
    async with ctx.session_factory() as session, session.begin():
        await session.execute(update(JobTable).values(run_at=utcnow() - timedelta(seconds=1)))


@pytest.mark.security
async def test_only_store_admins_get_in(api: StoreApi) -> None:
    async with api.db() as session, session.begin():
        reviewer = await add_staff(session)
        owner = await add_member(session, await add_publisher(session))
    callers = {
        401: [api.anonymous()],
        403: [await api.sign_in(reviewer), await api.sign_in(owner)],
    }
    for expected, clients in callers.items():
        for client in clients:
            assert (await client.get("/admin/signing")).status_code == expected
            assert (await client.post("/admin/signing/resign")).status_code == expected
    async with api.db() as session:
        assert list(await session.scalars(select(JobTable))) == []


async def test_status_follows_the_first_publish(
    admin: httpx.AsyncClient, job_context: JobContext
) -> None:
    assert await _status(admin) == NOTHING
    repository = await open_repository(job_context, published=False)
    assert await _status(admin) == {**NOTHING, "busy": True}, "root 有了，第一次发布在排队"

    await _run_jobs(job_context)
    status = await _status(admin)
    roles = {role.pop("role"): role for role in status.pop("roles")}
    assert status == {"pending_changes": 0, "busy": False, "last_error": None}
    assert {role: (item["version"], item["threshold"]) for role, item in roles.items()} == {
        "root": (1, 2),
        "targets": (1, 1),
        "snapshot": (1, 1),
        "timestamp": (1, 1),
    }
    root = repository.current_root.signed
    assert {role: item["key_ids"] for role, item in roles.items()} == {
        role.value: root.get_delegated_role(role.value).keyids for role in TufRole
    }
    lifetimes = {
        role: datetime.fromisoformat(item["expires_at"]) - datetime.fromisoformat(item["signed_at"])
        for role, item in roles.items()
        if role != "root"
    }
    assert lifetimes == {
        "targets": timedelta(days=30),
        "snapshot": timedelta(days=7),
        "timestamp": timedelta(hours=24),
    }


async def test_pending_changes_are_counted(
    admin: httpx.AsyncClient, job_context: JobContext
) -> None:
    repository = await open_repository(job_context)
    version_id = await repository.approve(function_package())
    assert (await _status(admin))["pending_changes"] == 1, "签名中的版本"
    await repository.publish()
    assert (await _status(admin))["pending_changes"] == 0
    await repository.request(version_id, VersionStatus.WITHDRAWN)
    assert (await _status(admin))["pending_changes"] == 1, "等着撤回的"


async def test_failure_is_shown_until_a_publish_succeeds(
    admin: httpx.AsyncClient, job_context: JobContext
) -> None:
    repository = await open_repository(job_context, published=False)
    repository.storage.fail_puts.add("metadata/timestamp.json")
    await _run_jobs(job_context)
    status = await _status(admin)
    assert (status["roles"], status["busy"]) == ([], True), "失败以后排着重试"
    assert status["last_error"].startswith("OSError：模拟写入失败")

    repository.storage.fail_puts.clear()
    await _make_failed_jobs_due(job_context)
    await _run_jobs(job_context)
    status = await _status(admin)
    assert (len(status["roles"]), status["busy"], status["last_error"]) == (4, False, None)


async def test_a_good_resign_does_not_hide_a_failed_publish(
    admin: httpx.AsyncClient, job_context: JobContext
) -> None:
    """重签每小时都成功，不能盖掉发布任务的失败。"""
    repository = await open_repository(job_context, published=False)
    repository.storage.fail_puts.add("metadata/timestamp.json")
    settings = job_context.settings.model_copy(update={"publish_max_attempts": 1})
    await _run_jobs(replace(job_context, settings=settings))
    async with job_context.session_factory() as session, session.begin():
        job = (await session.scalars(select(JobTable))).one()
        assert (job.kind, job.status) == (JobKind.PUBLISH_CHANGES.value, JobStatus.FAILED.value)
        session.add(
            JobTable(
                kind=JobKind.RESIGN.value,
                payload={},
                dedup_key="",
                priority=0,
                status=JobStatus.DONE.value,
            )
        )
    assert (await _status(admin))["last_error"].startswith("OSError")


async def test_a_good_publish_clears_an_older_resign_failure(
    admin: httpx.AsyncClient, job_context: JobContext
) -> None:
    """root 仪式之前重签一直失败；仪式做完、第一次发布成功以后，不用等下一次重签就清掉。"""
    async with job_context.session_factory() as session, session.begin():
        await enqueue(session, JobKind.RESIGN)
    settings = job_context.settings.model_copy(update={"job_max_attempts": 1})
    await _run_jobs(replace(job_context, settings=settings))
    assert (await _status(admin))["last_error"].startswith("RootMissingError：还没有 root")
    await open_repository(job_context, published=False)
    await _run_jobs(job_context)
    assert (await _status(admin))["last_error"] is None


async def test_resign_is_queued_for_the_worker(
    admin: httpx.AsyncClient, job_context: JobContext
) -> None:
    """store-api 没有签名密钥：只排一个任务，点两次也只有一个，worker 来签。"""
    repository = await open_repository(job_context)
    await _run_jobs(job_context)
    for _ in range(2):
        response = await admin.post("/admin/signing/resign")
        assert response.status_code == 202
        assert response.json()["busy"] is True
    async with job_context.session_factory() as session:
        kinds = await session.scalars(
            select(JobTable.kind).where(JobTable.status == JobStatus.QUEUED.value)
        )
        assert list(kinds) == [JobKind.RESIGN.value]
    assert (await repository.versions())[TufRole.TIMESTAMP] == 1

    await _run_jobs(job_context)
    assert (await repository.versions())[TufRole.TIMESTAMP] == 2
    assert (await _status(admin))["busy"] is False
    events = await audit_rows(job_context.session_factory, "signing.resign")
    actors = [event.actor_id for event in events]
    assert actors[-1] == "system", "worker 签完记一条"
    assert len(set(actors[:2])) == 1, "点的人各记一条"
    assert actors[0] != "system"
    assert events[-1].summary == {"timestamp": 2}
