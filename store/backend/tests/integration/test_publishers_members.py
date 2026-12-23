"""成员和邀请（docs/design/store-v1.md 4.2、4.3）：谁能管、最后一个负责人移不走。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.accounts.tables import StoreAccountTable
from app.enums import ActiveStatus, MemberRole, StaffRole
from app.publishers.rows import lock_publisher
from app.publishers.tables import (
    PublisherInvitationTable,
    PublisherMemberTable,
    PublisherTable,
)
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher, add_staff
from tests.support.audits import audit_brief, audit_rows
from tests.support.credentials import PASSWORD, idle_for, reload_account
from tests.support.locks import wait_until_blocked

pytestmark = [pytest.mark.integration, pytest.mark.security]
MEMBERS = "/publishers/example/members"
INVITATIONS = "/publishers/example/invitations"


@dataclass(frozen=True)
class Cast:
    publisher: PublisherTable
    owner: StoreAccountTable
    member: StoreAccountTable
    admin: StoreAccountTable


@pytest.fixture
async def cast(api: StoreApi) -> Cast:
    async with api.db() as session, session.begin():
        publisher = await add_publisher(session)
        return Cast(
            publisher=publisher,
            owner=await add_member(session, publisher),
            member=await add_member(session, publisher, MemberRole.MEMBER),
            admin=await add_staff(session, StaffRole.ADMIN),
        )


@pytest.fixture
async def owner(api: StoreApi, cast: Cast) -> httpx.AsyncClient:
    return await api.sign_in(cast.owner)


@pytest.fixture
async def admin(api: StoreApi, cast: Cast) -> httpx.AsyncClient:
    return await api.sign_in(cast.admin)


def _brief(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


async def _invite(client: httpx.AsyncClient, email: str, role: str = "member") -> httpx.Response:
    return await client.post(INVITATIONS, json={"email": email, "role": role})


async def test_owner_sees_members_and_open_invitations(
    cast: Cast, owner: httpx.AsyncClient, admin: httpx.AsyncClient
) -> None:
    created = (await _invite(owner, "new@example.test")).json()
    body = (await owner.get(MEMBERS)).json()
    assert [(row["account_id"], row["role"]) for row in body["members"]] == [
        (cast.owner.id, "owner"),
        (cast.member.id, "member"),
    ]
    (invitation,) = body["invitations"]
    # 链接只在创建时给一次
    assert created["url"]
    assert "url" not in invitation
    assert (invitation["id"], invitation["email"]) == (created["id"], "new@example.test")
    assert (await admin.get(MEMBERS)).json() == body


async def test_inviting_again_replaces_the_old_invitation(
    api: StoreApi, cast: Cast, owner: httpx.AsyncClient
) -> None:
    first = (await _invite(owner, "new@example.test")).json()
    second = (await _invite(owner, "new@example.test", "owner")).json()
    (listed,) = (await owner.get(MEMBERS)).json()["invitations"]
    assert (listed["id"], listed["role"]) == (second["id"], "owner")
    old_token = first["url"].rpartition("/")[2]
    assert (await api.anonymous().get(f"/invitations/{old_token}")).status_code == 404

    rows = await audit_rows(api.db, "member.invite")
    assert [(row.actor_id, row.target_id) for row in rows] == [
        (cast.owner.id, cast.publisher.id)
    ] * 2
    assert old_token not in repr([row.summary for row in rows])


async def test_admin_invites_owners_only(
    api: StoreApi, cast: Cast, admin: httpx.AsyncClient
) -> None:
    assert _brief(await _invite(admin, "new@example.test")) == (403, "PERMISSION_DENIED")
    assert (await _invite(admin, "new@example.test", "owner")).status_code == 201
    assert await audit_brief(api.db, "member.invite") == [
        ("denied", "PERMISSION_DENIED"),
        ("success", None),
    ]


async def test_emails_in_use_cannot_be_invited(
    api: StoreApi, cast: Cast, owner: httpx.AsyncClient
) -> None:
    async with api.db() as session, session.begin():
        other = await add_member(session, await add_publisher(session, "beta", namespaces=()))
        # 停用着、但没移除的，还属于原来的发布者
        suspended = await add_member(session, cast.publisher, MemberRole.MEMBER)
        suspended.status = ActiveStatus.DISABLED.value
    for account in (cast.member, other, cast.admin, suspended):
        assert _brief(await _invite(owner, account.email)) == (409, "EMAIL_TAKEN")
    async with api.db() as session:
        count = select(func.count()).select_from(PublisherInvitationTable)
        assert await session.scalar(count) == 0


@pytest.mark.parametrize("steps", [("disable", "remove"), ("remove", "disable")])
async def test_disabled_by_staff_cannot_be_undone_by_inviting_again(
    api: StoreApi,
    cast: Cast,
    owner: httpx.AsyncClient,
    admin: httpx.AsyncClient,
    steps: tuple[str, str],
) -> None:
    """管理员停用的账号，负责人「移除再邀请」恢复不了，先后顺序无关；要管理员启用以后才行。

    挡下时的回答和别的用着的邮箱一样，看不出是被停用的。
    """
    account = f"/admin/accounts/{cast.member.id}"
    for step in steps:
        if step == "disable":
            assert (await admin.post(f"{account}/disable")).status_code == 200
        else:
            assert (await owner.delete(f"{MEMBERS}/{cast.member.id}")).status_code == 204
    in_use = (await _invite(owner, cast.owner.email)).json()
    for client, role in ((owner, "member"), (admin, "owner")):
        blocked = await _invite(client, cast.member.email, role)
        assert _brief(blocked) == (409, "EMAIL_TAKEN")
        assert blocked.json()["title"] == in_use["title"]
    async with api.db() as session:
        count = select(func.count()).select_from(PublisherInvitationTable)
        assert await session.scalar(count) == 0

    assert (await admin.post(f"{account}/enable")).status_code == 200
    assert (await _invite(owner, cast.member.email)).status_code == 201


async def test_uninvite(api: StoreApi, cast: Cast, owner: httpx.AsyncClient) -> None:
    created = (await _invite(owner, "new@example.test")).json()
    async with api.db() as session, session.begin():
        beta = await add_member(session, await add_publisher(session, "beta", namespaces=()))
    # 别的发布者的邀请删不了
    beta_client = await api.sign_in(beta)
    foreign = f"/publishers/beta/invitations/{created['id']}"
    assert _brief(await beta_client.delete(foreign)) == (404, "INVITATION_NOT_FOUND")

    path = f"{INVITATIONS}/{created['id']}"
    assert (await owner.delete(path)).status_code == 204
    assert _brief(await owner.delete(path)) == (404, "INVITATION_NOT_FOUND")
    token = created["url"].rpartition("/")[2]
    assert (await api.anonymous().get(f"/invitations/{token}")).status_code == 404
    assert await audit_brief(api.db, "member.uninvite") == [
        ("denied", "INVITATION_NOT_FOUND"),
        ("success", None),
        ("denied", "INVITATION_NOT_FOUND"),
    ]


async def test_remove_member_disables_the_account_and_its_sessions(
    api: StoreApi, cast: Cast, owner: httpx.AsyncClient
) -> None:
    signed_in = await api.sign_in(cast.member)
    assert (await owner.delete(f"{MEMBERS}/{cast.member.id}")).status_code == 204
    assert (await signed_in.get("/me")).json()["code"] == "UNAUTHENTICATED"
    assert (await reload_account(api.db, cast.member.id)).status == "disabled"
    async with api.db() as session:
        assert await session.get(PublisherMemberTable, cast.member.id) is None
    (event,) = await audit_rows(api.db, "member.remove")
    assert (event.target_type, event.target_id) == ("publisher", cast.publisher.id)
    assert event.summary == {
        "account_id": cast.member.id,
        "email": cast.member.email,
        "role": "member",
        "cancelled_invitations": 0,
    }
    assert _brief(await owner.delete(f"{MEMBERS}/{cast.member.id}")) == (404, "MEMBER_NOT_FOUND")


async def _accept(api: StoreApi, token: str) -> int:
    body = {"display_name": "新成员", "password": PASSWORD}
    return (await api.anonymous().post(f"/invitations/{token}/accept", json=body)).status_code


async def _open_token(client: httpx.AsyncClient, email: str) -> str:
    response = await _invite(client, email, "owner")
    assert response.status_code == 201, response.text
    return str(response.json()["url"].rpartition("/")[2])


@pytest.mark.parametrize("action", ["member.remove", "account.disable"])
async def test_invitations_end_with_the_person_who_sent_them(
    api: StoreApi, cast: Cast, owner: httpx.AsyncClient, admin: httpx.AsyncClient, action: str
) -> None:
    """不能靠自己事先发好的邀请，换个邮箱再进来。别人发的、已经接受了的不受影响。"""
    async with api.db() as session, session.begin():
        leaving = await add_member(session, cast.publisher)
    client = await api.sign_in(leaving)
    accepted = await _open_token(client, "accepted@example.test")
    assert await _accept(api, accepted) == 204
    own = await _open_token(client, "second-self@example.test")
    others = await _open_token(owner, "newcomer@example.test")

    if action == "member.remove":
        assert (await owner.delete(f"{MEMBERS}/{leaving.id}")).status_code == 204
    else:
        assert (await admin.post(f"/admin/accounts/{leaving.id}/disable")).status_code == 200
    assert await _accept(api, own) == 404
    listed = (await owner.get(MEMBERS)).json()
    assert "accepted@example.test" in [row["email"] for row in listed["members"]]
    assert [row["email"] for row in listed["invitations"]] == ["newcomer@example.test"]
    assert await _accept(api, others) == 204
    (event,) = await audit_rows(api.db, action)
    assert event.summary["cancelled_invitations"] == 1


async def test_disabled_admin_leaves_no_way_in(
    api: StoreApi, cast: Cast, admin: httpx.AsyncClient
) -> None:
    """仓库管理员能邀请负责人，停用他以后邀请一样作废。"""
    async with api.db() as session, session.begin():
        leaving = await add_staff(session, StaffRole.ADMIN)
    token = await _open_token(await api.sign_in(leaving), "second-self@example.test")
    assert (await admin.post(f"/admin/accounts/{leaving.id}/disable")).status_code == 200
    assert await _accept(api, token) == 404


async def test_inviter_disabled_while_waiting_for_the_lock(
    api: StoreApi, cast: Cast, admin: httpx.AsyncClient
) -> None:
    """通过守卫以后、写邀请之前被停用：不能在停用完了以后又多出一个他的邀请。"""
    async with api.db() as session, session.begin():
        leaving = await add_member(session, cast.publisher)
    client = await api.sign_in(leaving)
    async with api.db() as blocker, blocker.begin():
        await lock_publisher(blocker, cast.publisher.name)
        inviting = asyncio.create_task(_invite(client, "second-self@example.test"))
        await wait_until_blocked(api.db)
        disabled = await admin.post(f"/admin/accounts/{leaving.id}/disable")
        assert disabled.status_code == 200
    assert _brief(await inviting) == (401, "UNAUTHENTICATED")
    async with api.db() as session:
        count = select(func.count()).select_from(PublisherInvitationTable)
        assert await session.scalar(count) == 0
    assert await audit_brief(api.db, "member.invite") == [("denied", "UNAUTHENTICATED")]


async def test_last_owner_cannot_be_removed(
    api: StoreApi, cast: Cast, owner: httpx.AsyncClient
) -> None:
    path = f"{MEMBERS}/{cast.owner.id}"
    assert _brief(await owner.delete(path)) == (409, "LAST_OWNER")
    # 停用着的负责人不算
    async with api.db() as session, session.begin():
        second = await add_member(session, cast.publisher)
        second.status = ActiveStatus.DISABLED.value
    assert _brief(await owner.delete(path)) == (409, "LAST_OWNER")
    async with api.db() as session, session.begin():
        row = await session.get(StoreAccountTable, second.id)
        assert row is not None
        row.status = ActiveStatus.ACTIVE.value
    assert (await owner.delete(path)).status_code == 204
    assert (await owner.get("/me")).status_code == 401


@pytest.mark.parametrize("idle", [timedelta(0), timedelta(minutes=5)])
async def test_two_owners_removing_each_other_leave_one(
    api: StoreApi, cast: Cast, owner: httpx.AsyncClient, idle: timedelta
) -> None:
    """两边的会话都要更新最后活动时间时，也不会互相等死。"""
    async with api.db() as session, session.begin():
        second = await add_member(session, cast.publisher)
    second_client = await api.sign_in(second)
    await idle_for(api.db, idle)
    responses = await asyncio.gather(
        owner.delete(f"{MEMBERS}/{second.id}"),
        second_client.delete(f"{MEMBERS}/{cast.owner.id}"),
    )
    # 后到的那个：要么已经被移除（401），要么移不走最后一个负责人（409）
    codes = sorted(response.status_code for response in responses)
    assert codes[0] == 204
    assert codes[1] in {401, 409}
    async with api.db() as session:
        owners = select(func.count()).select_from(PublisherMemberTable).filter_by(role="owner")
        assert await session.scalar(owners) == 1


async def test_only_owners_remove_members(
    api: StoreApi, cast: Cast, admin: httpx.AsyncClient
) -> None:
    """成员由负责人管；仓库管理员要处理谁，用停用账号。"""
    path = f"{MEMBERS}/{cast.member.id}"
    assert _brief(await admin.delete(path)) == (404, "PUBLISHER_NOT_FOUND")
    member = await api.sign_in(cast.member)
    assert _brief(await member.delete(path)) == (403, "PERMISSION_DENIED")


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "members", None),
        ("POST", "invitations", {"email": "new@example.test", "role": "member"}),
        ("DELETE", "invitations/inv_x", None),
        ("DELETE", "members/acc_x", None),
        ("GET", "namespaces", None),
        ("POST", "namespaces", {"namespace": "com.other"}),
    ],
)
async def test_who_cannot_manage_a_publisher(
    api: StoreApi, cast: Cast, method: str, path: str, body: dict[str, str] | None
) -> None:
    """自己发布者的成员 403；别的发布者的负责人、审核员 404，和不存在的发布者分不出来。"""
    async with api.db() as session, session.begin():
        stranger = await add_member(session, await add_publisher(session, "beta", namespaces=()))
        reviewer = await add_staff(session)
    member = await api.sign_in(cast.member)
    response = await member.request(method, f"/publishers/example/{path}", json=body)
    assert _brief(response) == (403, "PERMISSION_DENIED")

    for account in (stranger, reviewer):
        client = await api.sign_in(account)
        answers = []
        for name in ("example", "unknown"):
            response = await client.request(method, f"/publishers/{name}/{path}", json=body)
            problem = response.json()
            answers.append((response.status_code, problem["code"], problem["title"]))
        assert answers == [(404, "PUBLISHER_NOT_FOUND", "发布者不存在")] * 2
    assert len(await audit_rows(api.db, "access.denied")) == 5
    async with api.db() as session:
        count = select(func.count()).select_from(PublisherInvitationTable)
        assert await session.scalar(count) == 0


async def test_disabled_publisher_can_look_but_not_change(
    api: StoreApi, cast: Cast, owner: httpx.AsyncClient, admin: httpx.AsyncClient
) -> None:
    created = (await _invite(owner, "new@example.test")).json()
    await admin.patch("/publishers/example", json={"status": "disabled"})
    assert (await owner.get(MEMBERS)).status_code == 200
    for response in (
        await _invite(owner, "other@example.test"),
        await owner.delete(f"{INVITATIONS}/{created['id']}"),
        await owner.delete(f"{MEMBERS}/{cast.member.id}"),
    ):
        assert _brief(response) == (403, "PUBLISHER_DISABLED")
    # 仓库管理员还能处理
    assert (await _invite(admin, "other@example.test", "owner")).status_code == 201
    assert (await admin.delete(f"{INVITATIONS}/{created['id']}")).status_code == 204
