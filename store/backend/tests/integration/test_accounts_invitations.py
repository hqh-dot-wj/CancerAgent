"""打开和接受发布者的邀请（docs/design/store-v1.md 4.2）。发邀请在 test_publishers_members.py。"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from app.accounts.management import reset_link
from app.accounts.tables import StoreAccountTable
from app.enums import ActiveStatus, MemberRole, StaffRole
from app.ids import utcnow
from app.publishers.tables import (
    PublisherInvitationTable,
    PublisherMemberTable,
    PublisherTable,
)
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher, add_staff
from tests.support.audits import audit_brief, audit_rows
from tests.support.credentials import (
    NEW_PASSWORD,
    PASSWORD,
    bind_totp,
    give_password,
    reload_account,
)

pytestmark = [pytest.mark.integration, pytest.mark.security]
EMAIL = "newcomer@example.test"


@pytest.fixture
async def owner(api: StoreApi) -> StoreAccountTable:
    async with api.db() as session, session.begin():
        return await add_member(session, await add_publisher(session))


async def _invite(
    api: StoreApi, owner: StoreAccountTable, email: str = EMAIL, role: str = "member"
) -> str:
    client = await api.sign_in(owner)
    body = {"email": email, "role": role}
    response = await client.post("/publishers/example/invitations", json=body)
    assert response.status_code == 201, response.text
    prefix, _, token = response.json()["url"].rpartition("/")
    assert prefix == "http://localhost:5175/invitations"
    return token


async def _accept(api: StoreApi, token: str, password: str = PASSWORD) -> httpx.Response:
    body = {"display_name": " 新成员 ", "password": password}
    return await api.anonymous().post(f"/invitations/{token}/accept", json=body)


async def _login(api: StoreApi, email: str, password: str = PASSWORD) -> httpx.Response:
    return await api.anonymous().post("/auth/login", json={"email": email, "password": password})


async def test_newcomer_sees_the_invitation_joins_and_logs_in(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    token = await _invite(api, owner, "Newcomer@Example.test")
    info = (await api.anonymous().get(f"/invitations/{token}")).json()
    expires_at = info.pop("expires_at")
    assert expires_at > utcnow().isoformat()
    assert info == {
        "publisher": {"name": "example", "display_name": "example 科技"},
        "email": EMAIL,
        "role": "member",
    }
    assert (await _accept(api, token)).status_code == 204
    me = (await _login(api, EMAIL)).json()
    assert (me["display_name"], me["publisher"]["role"]) == ("新成员", "member")

    (joined,) = await audit_rows(api.db, "member.join")
    assert (joined.actor_id, joined.actor_email) == (me["id"], EMAIL)
    assert joined.target_type == "publisher"
    assert joined.summary["role"] == "member"
    # 用过了
    again = await _accept(api, token)
    assert (again.status_code, again.json()["code"]) == (404, "LINK_INVALID")
    assert (await api.anonymous().get(f"/invitations/{token}")).status_code == 404


async def test_removed_member_comes_back_with_new_credentials(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    async with api.db() as session, session.begin():
        publisher = await session.scalar(select(PublisherTable))
        assert publisher is not None
        member = await add_member(session, publisher, MemberRole.MEMBER)
        await give_password(member)
        bind_totp(member, api.settings)
        member.locked_until = utcnow() + timedelta(minutes=10)
        old_link = await reset_link(session, api.settings, email=member.email)
    old_session = await api.sign_in(member)
    client = await api.sign_in(owner)
    path = f"/publishers/example/members/{member.id}"
    assert (await client.delete(path)).status_code == 204

    token = await _invite(api, owner, member.email, "owner")
    assert (await _accept(api, token, NEW_PASSWORD)).status_code == 204
    row = await reload_account(api.db, member.id)
    assert (row.status, row.display_name) == ("active", "新成员")
    assert (row.totp_secret_enc, row.totp_last_step, row.locked_until) == (None, None, None)
    assert (await _login(api, member.email, PASSWORD)).status_code == 401
    me = (await _login(api, member.email, NEW_PASSWORD)).json()
    assert (me["id"], me["publisher"]["role"]) == (member.id, "owner")
    assert (await old_session.get("/me")).status_code == 401
    # 离开之前发的重置链接，不能拿来改现在的密码
    link = f"/account-links/{old_link.url.rpartition('/')[2]}"
    assert (await api.anonymous().get(link)).json()["code"] == "LINK_INVALID"
    reset = await api.anonymous().post(f"{link}/accept", json={"password": PASSWORD})
    assert (reset.status_code, reset.json()["code"]) == (404, "LINK_INVALID")


async def _removed_member(api: StoreApi, owner: StoreAccountTable) -> StoreAccountTable:
    """加一个有密码的成员，再由负责人移除。"""
    async with api.db() as session, session.begin():
        publisher = await session.scalar(select(PublisherTable))
        assert publisher is not None
        member = await add_member(session, publisher, MemberRole.MEMBER)
        await give_password(member)
    client = await api.sign_in(owner)
    path = f"/publishers/example/members/{member.id}"
    assert (await client.delete(path)).status_code == 204
    return member


async def _admin(api: StoreApi) -> httpx.AsyncClient:
    async with api.db() as session, session.begin():
        admin = await add_staff(session, StaffRole.ADMIN)
    return await api.sign_in(admin)


async def test_removed_then_enabled_account_can_be_invited_again(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    """移除以后又被管理员启用的账号登录得了，但不属于哪个发布者：一样能重新邀请，换新密码。"""
    member = await _removed_member(api, owner)
    admin = await _admin(api)
    assert (await admin.post(f"/admin/accounts/{member.id}/enable")).status_code == 200
    old_session = await api.sign_in(member)
    assert (await old_session.get("/me")).json()["publisher"] is None

    token = await _invite(api, owner, member.email)
    assert (await _accept(api, token, NEW_PASSWORD)).status_code == 204
    assert (await old_session.get("/me")).status_code == 401
    assert (await _login(api, member.email, PASSWORD)).status_code == 401
    me = (await _login(api, member.email, NEW_PASSWORD)).json()
    assert (me["id"], me["publisher"]["role"]) == (member.id, "member")


async def test_disabled_by_staff_while_the_invitation_was_open(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    """邀请发出去以后管理员才停用：接受时一样挡下，账号什么都没变。"""
    member = await _removed_member(api, owner)
    token = await _invite(api, owner, member.email)
    admin = await _admin(api)
    assert (await admin.post(f"/admin/accounts/{member.id}/disable")).status_code == 200

    response = await _accept(api, token, NEW_PASSWORD)
    assert (response.status_code, response.json()["code"]) == (409, "EMAIL_TAKEN")
    row = await reload_account(api.db, member.id)
    assert (row.status, row.password_hash) == ("disabled", member.password_hash)
    async with api.db() as session:
        assert await session.get(PublisherMemberTable, member.id) is None
    assert await audit_brief(api.db, "member.join") == [("denied", "EMAIL_TAKEN")]


async def test_disabling_and_accepting_at_once_ends_disabled(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    """谁先谁后都一样：管理员停用成功以后，账号不会因为正好在接受邀请而活过来。"""
    member = await _removed_member(api, owner)
    token = await _invite(api, owner, member.email)
    admin = await _admin(api)
    disabled, accepted = await asyncio.gather(
        admin.post(f"/admin/accounts/{member.id}/disable"), _accept(api, token, NEW_PASSWORD)
    )
    assert disabled.status_code == 200
    assert accepted.status_code in {204, 409}
    row = await reload_account(api.db, member.id)
    assert (row.status, row.disabled_by_staff) == ("disabled", True)


async def test_email_taken_while_the_invitation_was_open(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    """发邀请以后，这个邮箱在别处有了账号：不能借邀请把别人的账号改掉。"""
    token = await _invite(api, owner)
    async with api.db() as session, session.begin():
        staff = await add_staff(session)
        staff.email = EMAIL
        await give_password(staff)
    response = await _accept(api, token, NEW_PASSWORD)
    assert (response.status_code, response.json()["code"]) == (409, "EMAIL_TAKEN")
    row = await reload_account(api.db, staff.id)
    assert (row.password_hash, row.kind) == (staff.password_hash, "staff")
    assert await audit_brief(api.db, "member.join") == [("denied", "EMAIL_TAKEN")]


async def test_disabled_publisher_cannot_be_joined(api: StoreApi, owner: StoreAccountTable) -> None:
    token = await _invite(api, owner)
    async with api.db() as session, session.begin():
        await session.execute(update(PublisherTable).values(status=ActiveStatus.DISABLED.value))
    response = await _accept(api, token)
    assert (response.status_code, response.json()["code"]) == (403, "PUBLISHER_DISABLED")
    async with api.db() as session, session.begin():
        found = await session.scalar(select(StoreAccountTable).filter_by(email=EMAIL))
        assert found is None
        await session.execute(update(PublisherTable).values(status=ActiveStatus.ACTIVE.value))
    # 启用以后原来的邀请还能用
    assert (await _accept(api, token)).status_code == 204


async def test_expired_unknown_and_cancelled_invitations_look_the_same(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    expired = await _invite(api, owner)
    async with api.db() as session, session.begin():
        await session.execute(update(PublisherInvitationTable).values(expires_at=utcnow()))
    cancelled = await _invite(api, owner, "other@example.test")
    client = await api.sign_in(owner)
    listed = (await client.get("/publishers/example/members")).json()["invitations"]
    assert [row["email"] for row in listed] == ["other@example.test"]
    path = f"/publishers/example/invitations/{listed[0]['id']}"
    assert (await client.delete(path)).status_code == 204
    for token in (expired, cancelled, "unknown-token"):
        for response in (
            await api.anonymous().get(f"/invitations/{token}"),
            await _accept(api, token),
        ):
            assert (response.status_code, response.json()["code"]) == (404, "LINK_INVALID")


async def test_an_invitation_accepted_twice_at_once_joins_once(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    token = await _invite(api, owner)
    responses = await asyncio.gather(*(_accept(api, token) for _ in range(4)))
    assert sorted(response.status_code for response in responses) == [204, 404, 404, 404]


async def test_two_publishers_inviting_one_email_only_one_gets_it(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    """两个发布者的邀请同时接受：账号只有一个，另一个 409，不是 500。"""
    async with api.db() as session, session.begin():
        other = await add_member(session, await add_publisher(session, "beta", namespaces=()))
    tokens = [await _invite(api, owner)]
    client = await api.sign_in(other)
    body = {"email": EMAIL, "role": "member"}
    created = await client.post("/publishers/beta/invitations", json=body)
    tokens.append(created.json()["url"].rpartition("/")[2])

    responses = await asyncio.gather(*(_accept(api, token) for token in tokens))
    assert sorted(response.status_code for response in responses) == [204, 409]
    async with api.db() as session:
        account = await session.scalar(select(StoreAccountTable).filter_by(email=EMAIL))
        assert account is not None
        assert await session.get(PublisherMemberTable, account.id) is not None
