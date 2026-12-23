"""账号管理（docs/design/store-v1.md 4.2、4.9）：列表、停用、启用，只有仓库管理员能做。"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.accounts.tables import StoreAccountTable
from app.enums import ActiveStatus, MemberRole, StaffRole
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher, add_staff
from tests.support.audits import audit_brief, audit_rows
from tests.support.credentials import PASSWORD, give_password, idle_for, reload_account

pytestmark = [pytest.mark.integration, pytest.mark.security]


@pytest.fixture
async def admin(api: StoreApi) -> StoreAccountTable:
    async with api.db() as session, session.begin():
        return await add_staff(session, StaffRole.ADMIN)


@pytest.fixture
async def client(api: StoreApi, admin: StoreAccountTable) -> httpx.AsyncClient:
    return await api.sign_in(admin)


async def _list(client: httpx.AsyncClient, **params: str | int) -> list[str]:
    response = await client.get("/admin/accounts", params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


async def test_list_shows_everyone_newest_first(
    api: StoreApi, admin: StoreAccountTable, client: httpx.AsyncClient
) -> None:
    async with api.db() as session, session.begin():
        publisher = await add_publisher(session, status=ActiveStatus.DISABLED)
        member = await add_member(session, publisher, MemberRole.MEMBER)
        removed = await add_staff(session, totp=False)
    page = (await client.get("/admin/accounts")).json()
    assert [item["id"] for item in page["items"]] == [removed.id, member.id, admin.id]
    assert (page["total"], page["has_more"]) == (3, False)
    assert page["items"][1]["publisher"] == {
        "name": "example",
        "display_name": "example 科技",
        "status": "disabled",
        "role": "member",
    }
    assert (page["items"][0]["totp_enabled"], page["items"][0]["publisher"]) == (False, None)
    assert "password_hash" not in str(page)


async def test_list_filters_and_pages(
    api: StoreApi, admin: StoreAccountTable, client: httpx.AsyncClient
) -> None:
    async with api.db() as session, session.begin():
        publisher = await add_publisher(session)
        members = [await add_member(session, publisher, MemberRole.MEMBER) for _ in range(5)]
        members[0].email = "wang_li@example.test"
        members[1].email = "wangxli@example.test"
        members[2].display_name = "王力"
        members[3].status = ActiveStatus.DISABLED.value
    assert await _list(client, kind="staff") == [admin.id]
    assert await _list(client, status="disabled") == [members[3].id]
    # 下划线、百分号按字面匹配
    assert await _list(client, q="WANG_li") == [members[0].id]
    assert await _list(client, q="%") == []
    assert await _list(client, q="王力") == [members[2].id]

    seen: list[str] = []
    cursor = None
    while True:
        params = {"limit": 2, "kind": "publisher"} | ({"cursor": cursor} if cursor else {})
        page = (await client.get("/admin/accounts", params=params)).json()
        assert page["total"] == len(members)
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [member.id for member in reversed(members)]
    assert (await client.get("/admin/accounts?cursor=x")).json()["code"] == "INVALID_CURSOR"


async def test_disable_ends_sessions_at_once_and_blocks_login(
    api: StoreApi, client: httpx.AsyncClient
) -> None:
    async with api.db() as session, session.begin():
        owner = await add_member(session, await add_publisher(session))
        await give_password(owner)
    signed_in = await api.sign_in(owner)
    assert (await signed_in.get("/me")).status_code == 200

    response = await client.post(f"/admin/accounts/{owner.id}/disable")
    assert (response.status_code, response.json()["status"]) == (200, "disabled")
    assert (await signed_in.get("/me")).json()["code"] == "UNAUTHENTICATED"
    login = {"email": owner.email, "password": PASSWORD}
    assert (await api.anonymous().post("/auth/login", json=login)).status_code == 401

    # 启用以后能登录，以前的会话不会活过来
    response = await client.post(f"/admin/accounts/{owner.id}/enable")
    assert (response.status_code, response.json()["status"]) == (200, "active")
    assert (await signed_in.get("/me")).status_code == 401
    assert (await api.anonymous().post("/auth/login", json=login)).status_code == 200


async def test_repeating_disable_or_enable_changes_and_audits_nothing(
    api: StoreApi, client: httpx.AsyncClient
) -> None:
    async with api.db() as session, session.begin():
        reviewer = await add_staff(session)
    for action in ("disable", "disable", "enable", "enable"):
        assert (await client.post(f"/admin/accounts/{reviewer.id}/{action}")).status_code == 200
    actions = [row.action for row in await audit_rows(api.db)]
    assert actions == ["account.disable", "account.enable"]
    (event, _) = await audit_rows(api.db)
    assert (event.target_type, event.target_id) == ("account", reviewer.id)


async def test_an_account_its_owner_removed_can_still_be_disabled(
    api: StoreApi, client: httpx.AsyncClient
) -> None:
    """移除成员时账号已经停用了。管理员再停用一次，记成管理员的决定，也进审计；启用以后清掉。"""
    async with api.db() as session, session.begin():
        publisher = await add_publisher(session)
        owner = await add_member(session, publisher)
        member = await add_member(session, publisher, MemberRole.MEMBER)
    owner_client = await api.sign_in(owner)
    removed = await owner_client.delete(f"/publishers/example/members/{member.id}")
    assert removed.status_code == 204
    row = await reload_account(api.db, member.id)
    assert (row.status, row.disabled_by_staff) == ("disabled", False)

    for action, expected in (
        ("disable", ("disabled", True)),
        ("disable", ("disabled", True)),
        ("enable", ("active", False)),
    ):
        response = await client.post(f"/admin/accounts/{member.id}/{action}")
        assert (response.status_code, response.json()["status"]) == (200, expected[0])
        row = await reload_account(api.db, member.id)
        assert (row.status, row.disabled_by_staff) == expected
    actions = [event.action for event in await audit_rows(api.db)]
    assert actions == ["member.remove", "account.disable", "account.enable"]


async def test_admin_cannot_disable_self(
    api: StoreApi, admin: StoreAccountTable, client: httpx.AsyncClient
) -> None:
    async with api.db() as session, session.begin():
        await add_staff(session, StaffRole.ADMIN)
    response = await client.post(f"/admin/accounts/{admin.id}/disable")
    assert (response.status_code, response.json()["code"]) == (409, "CANNOT_DISABLE_SELF")
    assert await audit_brief(api.db, "account.disable") == [("denied", "CANNOT_DISABLE_SELF")]
    assert (await client.get("/me")).status_code == 200


@pytest.mark.parametrize("idle", [timedelta(0), timedelta(minutes=5)])
async def test_two_admins_disabling_each_other_leave_one(
    api: StoreApi, admin: StoreAccountTable, client: httpx.AsyncClient, idle: timedelta
) -> None:
    """两边的会话都要更新最后活动时间时，也不会互相等死。"""
    async with api.db() as session, session.begin():
        other = await add_staff(session, StaffRole.ADMIN)
    other_client = await api.sign_in(other)
    await idle_for(api.db, idle)
    responses = await asyncio.gather(
        client.post(f"/admin/accounts/{other.id}/disable"),
        other_client.post(f"/admin/accounts/{admin.id}/disable"),
    )
    # 后到的那个：要么已经被停用（401），要么停不掉最后一个管理员（409）
    assert sorted(response.status_code for response in responses)[0] == 200
    assert sorted(response.status_code for response in responses)[1] in {401, 409}
    async with api.db() as session:
        stmt = select(StoreAccountTable.id).filter_by(staff_role="admin", status="active")
        assert len(list(await session.scalars(stmt))) == 1


async def test_unknown_account_is_404(client: httpx.AsyncClient) -> None:
    for action in ("disable", "enable"):
        response = await client.post(f"/admin/accounts/acc_unknown/{action}")
        assert (response.status_code, response.json()["code"]) == (404, "ACCOUNT_NOT_FOUND")


async def test_only_admins_manage_accounts(api: StoreApi, admin: StoreAccountTable) -> None:
    async with api.db() as session, session.begin():
        reviewer = await add_staff(session)
        owner = await add_member(session, await add_publisher(session))
    for account in (reviewer, owner):
        caller = await api.sign_in(account)
        for method, path in (
            ("GET", "/admin/accounts"),
            ("POST", f"/admin/accounts/{admin.id}/disable"),
            ("POST", f"/admin/accounts/{admin.id}/enable"),
        ):
            response = await caller.request(method, path)
            assert (response.status_code, response.json()["code"]) == (403, "PERMISSION_DENIED")
    assert await audit_brief(api.db, "access.denied") == [("denied", "PERMISSION_DENIED")] * 6
    assert (await api.anonymous().get("/admin/accounts")).status_code == 401
