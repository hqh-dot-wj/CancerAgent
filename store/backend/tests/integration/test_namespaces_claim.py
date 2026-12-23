"""命名空间的申领、分配和收回（docs/design/store-v1.md 4.3）：一个命名空间只属于一个发布者。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update

from app.enums import ActiveStatus, MemberRole, NamespaceStatus, StaffRole
from app.ids import utcnow
from app.jobs.tables import JobTable
from app.publishers.access import find_namespace_owner
from app.publishers.tables import NamespaceTable, PublisherTable
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher, add_staff
from tests.support.audits import audit_brief, audit_rows

pytestmark = [pytest.mark.integration, pytest.mark.security]
NAMESPACE = "com.fresh"


@dataclass(frozen=True)
class Cast:
    alpha: PublisherTable
    beta: PublisherTable
    owner: httpx.AsyncClient
    rival: httpx.AsyncClient
    admin: httpx.AsyncClient


@pytest.fixture
async def cast(api: StoreApi) -> Cast:
    async with api.db() as session, session.begin():
        alpha = await add_publisher(session, "alpha", namespaces=("com.alpha",))
        beta = await add_publisher(session, "beta", namespaces=())
        accounts = [
            await add_member(session, alpha),
            await add_member(session, beta),
            await add_staff(session, StaffRole.ADMIN),
        ]
    owner, rival, admin = [await api.sign_in(account) for account in accounts]
    return Cast(alpha=alpha, beta=beta, owner=owner, rival=rival, admin=admin)


async def _claim(
    client: httpx.AsyncClient, publisher: str, namespace: str = NAMESPACE
) -> httpx.Response:
    path = f"/publishers/{publisher}/namespaces"
    return await client.post(path, json={"namespace": namespace})


async def _alter(api: StoreApi, **values: Any) -> None:
    async with api.db() as session, session.begin():
        stmt = update(NamespaceTable).where(NamespaceTable.name == NAMESPACE)
        await session.execute(stmt.values(**values))


def _brief(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


async def test_claim_tells_the_owner_which_record_to_add(api: StoreApi, cast: Cast) -> None:
    before = utcnow()
    response = await _claim(cast.owner, "alpha")
    assert response.status_code == 201
    body = response.json()
    assert (body["name"], body["status"]) == (NAMESPACE, "pending")
    assert body["record_name"] == "_agentpkg-challenge.fresh.com"
    token = body["record_value"].removeprefix("agentpkg-verification=")
    assert len(token) == 43
    assert (body["verifying"], body["verified_at"], body["last_error"]) == (False, None, None)
    async with api.db() as session:
        row = await session.get(NamespaceTable, NAMESPACE)
        assert row is not None
        assert row.token == token
        assert timedelta(0) <= row.expires_at - before - timedelta(days=7) < timedelta(minutes=1)
        # 没验证之前不算数
        assert await find_namespace_owner(session, NAMESPACE) is None
    (event,) = await audit_rows(api.db, "namespace.claim")
    assert (event.target_type, event.target_id) == ("namespace", NAMESPACE)
    assert event.summary == {"publisher_id": cast.alpha.id}


async def test_claiming_again_keeps_the_same_token(api: StoreApi, cast: Cast) -> None:
    first = (await _claim(cast.owner, "alpha")).json()
    again = await _claim(cast.owner, "alpha")
    assert (again.status_code, again.json()) == (201, first)
    verified = (await _claim(cast.owner, "alpha", "com.alpha")).json()
    assert (verified["status"], verified["record_value"]) == ("verified", None)
    assert len(await audit_rows(api.db, "namespace.claim")) == 1


@pytest.mark.parametrize("round_", range(3))
async def test_simultaneous_claims_have_one_winner(api: StoreApi, cast: Cast, round_: int) -> None:
    """数据库只让一个成功，另一个是 409，不是 500。"""
    responses = await asyncio.gather(_claim(cast.owner, "alpha"), _claim(cast.rival, "beta"))
    assert sorted(response.status_code for response in responses) == [201, 409]
    loser = next(response for response in responses if response.status_code == 409)
    assert loser.json()["code"] == "NAMESPACE_TAKEN"
    assert sorted(await audit_brief(api.db, "namespace.claim"), key=str) == [
        ("denied", "NAMESPACE_TAKEN"),
        ("success", None),
    ]


@pytest.mark.parametrize("change", ["expired", "revoked"])
async def test_simultaneous_claims_on_a_free_row_have_one_winner(
    api: StoreApi, cast: Cast, change: str
) -> None:
    """过期、收回以后那一行还在，两个发布者同时改写它，也只有一个成功。"""
    old = (await _claim(cast.owner, "alpha")).json()["record_value"]
    if change == "expired":
        await _alter(api, expires_at=utcnow())
    else:
        await _alter(api, status=NamespaceStatus.REVOKED.value)
    responses = await asyncio.gather(
        *(_claim(client, name) for client, name in ((cast.owner, "alpha"), (cast.rival, "beta")))
    )
    assert sorted(response.status_code for response in responses) == [201, 409]
    winner = next(response.json() for response in responses if response.status_code == 201)
    assert winner["record_value"] not in (None, old)


@pytest.mark.parametrize(
    "change",
    [
        {"status": NamespaceStatus.PENDING.value},
        {"status": NamespaceStatus.VERIFIED.value, "verified_at": utcnow()},
        {
            "status": NamespaceStatus.VERIFIED.value,
            "verified_at": utcnow(),
            "expires_at": utcnow() - timedelta(days=1),
        },
    ],
)
async def test_someone_elses_namespace_cannot_be_claimed(
    api: StoreApi, cast: Cast, change: dict[str, Any]
) -> None:
    """正在申领的、已经认证的都不行；认证过的不看申领的到期时间。"""
    await _claim(cast.owner, "alpha")
    await _alter(api, **change)
    assert _brief(await _claim(cast.rival, "beta")) == (409, "NAMESPACE_TAKEN")
    assert _brief(await _claim(cast.admin, "beta")) == (409, "NAMESPACE_TAKEN")
    async with api.db() as session:
        row = await session.get(NamespaceTable, NAMESPACE)
        assert row is not None
        assert row.publisher_id == cast.alpha.id


async def test_reclaiming_an_expired_claim_starts_clean(api: StoreApi, cast: Cast) -> None:
    old = (await _claim(cast.owner, "alpha")).json()
    await _alter(api, expires_at=utcnow(), last_checked_at=utcnow(), last_error="没有找到")
    listed = (await cast.owner.get("/publishers/alpha/namespaces")).json()
    assert [row["name"] for row in listed] == ["com.alpha", NAMESPACE]

    new = (await _claim(cast.owner, "alpha")).json()
    assert new["record_value"] != old["record_value"]
    assert (new["last_checked_at"], new["last_error"]) == (None, None)
    assert new["expires_at"] > utcnow().isoformat()


async def test_children_of_a_verified_namespace_belong_to_its_owner(cast: Cast) -> None:
    child = "com.alpha.tools"
    for client, name in ((cast.rival, "beta"), (cast.admin, "beta")):
        assert _brief(await _claim(client, name, child)) == (409, "NAMESPACE_TAKEN")
    assert (await _claim(cast.owner, "alpha", child)).status_code == 201
    # 只是名字开头相同的不算下级
    assert (await _claim(cast.rival, "beta", "com.alphabet")).status_code == 201


@pytest.mark.parametrize("namespace", ["com", "Com.fresh", "com.fresh.", "com.fr_esh", "a\x00.b"])
async def test_bad_format_is_400(cast: Cast, namespace: str) -> None:
    for client in (cast.owner, cast.admin):
        assert _brief(await _claim(client, "alpha", namespace)) == (400, "NAMESPACE_INVALID")


async def test_reserved_namespaces_are_assigned_by_admins_only(
    api: StoreApi, cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api.settings, "reserved_namespaces", "io.reserved.core, org.kept")
    # 自己、下级；上级也不行，认证了上级就能往下级里传包
    for namespace in ("org.kept", "org.kept.tools", "io.reserved"):
        assert _brief(await _claim(cast.owner, "alpha", namespace)) == (403, "NAMESPACE_RESERVED")
    assert (await _claim(cast.owner, "alpha", "org.keptother")).status_code == 201

    assigned = await _claim(cast.admin, "alpha", "org.kept")
    assert assigned.status_code == 201
    body = assigned.json()
    assert (body["status"], body["record_value"], body["expires_at"]) == ("verified", None, None)
    assert body["verified_at"] is not None
    async with api.db() as session:
        assert await find_namespace_owner(session, "org.kept.tools") == cast.alpha.id
    (event,) = await audit_rows(api.db, "namespace.assign")
    assert event.summary == {"publisher_id": cast.alpha.id}


async def test_admin_can_settle_a_pending_claim_of_the_same_publisher(cast: Cast) -> None:
    await _claim(cast.owner, "alpha")
    assert (await _claim(cast.admin, "alpha")).json()["status"] == "verified"


async def test_revoked_namespace_stops_counting_and_can_be_claimed_again(
    api: StoreApi, cast: Cast
) -> None:
    response = await cast.admin.delete("/namespaces/com.alpha")
    assert (response.status_code, response.json()["status"]) == (200, "revoked")
    assert response.json()["record_value"] is None
    async with api.db() as session:
        assert await find_namespace_owner(session, "com.alpha") is None
    # 再收回一次不变，也不重复记审计
    assert (await cast.admin.delete("/namespaces/com.alpha")).status_code == 200
    (event,) = await audit_rows(api.db, "namespace.revoke")
    assert event.summary == {"publisher_id": cast.alpha.id, "status": "verified"}

    claimed = (await _claim(cast.rival, "beta", "com.alpha")).json()
    assert (claimed["status"], claimed["verified_at"]) == ("pending", None)
    for namespace in ("com.unknown", "not-a-namespace"):
        missing = await cast.admin.delete(f"/namespaces/{namespace}")
        assert _brief(missing) == (404, "NAMESPACE_NOT_FOUND")


async def test_verify_queues_one_job_and_shows_progress(api: StoreApi, cast: Cast) -> None:
    await _claim(cast.owner, "alpha")
    for _ in range(2):
        response = await cast.owner.post(f"/namespaces/{NAMESPACE}/verify")
        assert (response.status_code, response.json()["verifying"]) == (202, True)
    async with api.db() as session, session.begin():
        (job,) = await session.scalars(select(JobTable))
        assert (job.kind, job.payload) == ("verify_namespace", {"namespace": NAMESPACE})
        job.status = "running"
        job.lease_until = utcnow()
    listed = (await cast.owner.get("/publishers/alpha/namespaces")).json()
    assert {row["name"]: row["verifying"] for row in listed} == {
        "com.alpha": False,
        NAMESPACE: True,
    }
    async with api.db() as session, session.begin():
        await session.execute(update(JobTable).values(status="done", lease_until=None))
    listed = (await cast.owner.get("/publishers/alpha/namespaces")).json()
    assert [row["verifying"] for row in listed] == [False, False]


async def test_verify_needs_an_open_claim(api: StoreApi, cast: Cast) -> None:
    await _claim(cast.owner, "alpha")
    path = f"/namespaces/{NAMESPACE}/verify"
    await _alter(api, expires_at=utcnow())
    assert _brief(await cast.owner.post(path)) == (409, "NAMESPACE_CLAIM_EXPIRED")
    await _alter(api, status=NamespaceStatus.REVOKED.value)
    assert _brief(await cast.owner.post(path)) == (409, "NAMESPACE_CLAIM_EXPIRED")
    # 已经认证的不用再查
    verified = await cast.owner.post("/namespaces/com.alpha/verify")
    assert (verified.status_code, verified.json()["verifying"]) == (202, False)
    async with api.db() as session:
        assert list(await session.scalars(select(JobTable))) == []


async def test_only_the_claiming_owner_can_verify(api: StoreApi, cast: Cast) -> None:
    """别人一律 404，和没人申领的分不出来。"""
    await _claim(cast.owner, "alpha")
    async with api.db() as session, session.begin():
        accounts = [
            await add_member(session, cast.alpha, MemberRole.MEMBER),
            await add_staff(session),
        ]
    outsiders = [await api.sign_in(account) for account in accounts]
    for client in (cast.rival, cast.admin, *outsiders):
        answers = []
        for namespace in (NAMESPACE, "com.unknown", "not-a-namespace"):
            response = await client.post(f"/namespaces/{namespace}/verify")
            answers.append((*_brief(response), response.json()["title"]))
        assert answers == [(404, "NAMESPACE_NOT_FOUND", "命名空间不存在")] * 3
    async with api.db() as session:
        assert list(await session.scalars(select(JobTable))) == []
    assert (await api.anonymous().post(f"/namespaces/{NAMESPACE}/verify")).status_code == 401


async def test_only_admins_revoke(api: StoreApi, cast: Cast) -> None:
    async with api.db() as session, session.begin():
        reviewer = await add_staff(session)
    for client in (cast.owner, await api.sign_in(reviewer)):
        response = await client.delete("/namespaces/com.alpha")
        assert _brief(response) == (403, "PERMISSION_DENIED")
    async with api.db() as session:
        assert await find_namespace_owner(session, "com.alpha") == cast.alpha.id


async def test_disabled_publisher_cannot_claim_or_verify(api: StoreApi, cast: Cast) -> None:
    await _claim(cast.owner, "alpha")
    async with api.db() as session, session.begin():
        await session.execute(update(PublisherTable).values(status=ActiveStatus.DISABLED.value))
    assert _brief(await _claim(cast.owner, "alpha", "com.more")) == (403, "PUBLISHER_DISABLED")
    verify = await cast.owner.post(f"/namespaces/{NAMESPACE}/verify")
    assert _brief(verify) == (403, "PUBLISHER_DISABLED")
    assert (await cast.owner.get("/publishers/alpha/namespaces")).status_code == 200
