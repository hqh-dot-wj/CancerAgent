"""仓库管理员管理发布者（docs/design/store-v1.md 4.3、4.9）：列表、新建、改名、停用。"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from sqlalchemy import event, func, select

from app.accounts.tables import StoreAccountTable
from app.enums import ActiveStatus, MemberRole, NamespaceStatus, PackageType, StaffRole
from app.ids import utcnow
from app.packages.tables import PackageTable
from app.publishers.tables import (
    NamespaceTable,
    PublisherInvitationTable,
    PublisherTable,
)
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher, add_staff
from tests.support.audits import audit_brief, audit_rows

pytestmark = [pytest.mark.integration, pytest.mark.security]
CREATE = {"name": "acme", "display_name": "Acme 科技", "owner_email": "Boss@Acme.test"}


@pytest.fixture
async def admin(api: StoreApi) -> httpx.AsyncClient:
    async with api.db() as session, session.begin():
        account = await add_staff(session, StaffRole.ADMIN)
    return await api.sign_in(account)


async def _seed(api: StoreApi, count: int) -> None:
    async with api.db() as session, session.begin():
        for index in range(count):
            spaces = (f"com.p{index}.b", f"com.p{index}.a")
            publisher = await add_publisher(session, f"pub-{index}", namespaces=spaces)
            for _ in range(index):
                await add_member(session, publisher, MemberRole.MEMBER)
            session.add_all(
                PackageTable(
                    id=f"com.p{index}.a/tool-{number}",
                    publisher_id=publisher.id,
                    type=PackageType.FUNCTION.value,
                    display_name="工具",
                    summary="测试用",
                )
                for number in range(index + 1)
            )


async def test_list_counts_members_packages_and_verified_namespaces(
    api: StoreApi, admin: httpx.AsyncClient
) -> None:
    await _seed(api, 3)
    async with api.db() as session, session.begin():
        first = await session.scalar(select(PublisherTable).filter_by(name="pub-0"))
        assert first is not None
        first.first_approved_at = utcnow()
        pending = await session.get(NamespaceTable, "com.p1.b")
        assert pending is not None
        pending.status = NamespaceStatus.PENDING.value
        await add_publisher(session, "empty", namespaces=())
    page = (await admin.get("/publishers")).json()
    rows = [
        (
            row["name"],
            row["member_count"],
            row["package_count"],
            row["namespaces"],
            row["is_new"],
        )
        for row in page["items"]
    ]
    # 新建的在前；命名空间只列已认证的
    assert rows == [
        ("empty", 0, 0, [], True),
        ("pub-2", 2, 3, ["com.p2.a", "com.p2.b"], True),
        ("pub-1", 1, 2, ["com.p1.a"], True),
        ("pub-0", 0, 1, ["com.p0.a", "com.p0.b"], False),
    ]
    assert page["total"] == 4


async def test_list_does_not_query_per_publisher(api: StoreApi, admin: httpx.AsyncClient) -> None:
    statements: list[str] = []

    def count(conn: object, cursor: object, statement: str, *_: object) -> None:
        statements.append(statement)

    engine = api.app.state.db.engine.sync_engine
    numbers = []
    for size in (1, 6):
        async with api.db() as session, session.begin():
            await session.execute(PackageTable.__table__.delete())
            await session.execute(PublisherTable.__table__.delete())
        await _seed(api, size)
        statements.clear()
        event.listen(engine, "before_cursor_execute", count)
        try:
            assert len((await admin.get("/publishers")).json()["items"]) == size
        finally:
            event.remove(engine, "before_cursor_execute", count)
        numbers.append(len(statements))
    assert numbers[0] == numbers[1]


async def test_list_filters_and_pages(api: StoreApi, admin: httpx.AsyncClient) -> None:
    await _seed(api, 5)
    async with api.db() as session, session.begin():
        await add_publisher(session, "off", namespaces=(), status=ActiveStatus.DISABLED)

    async def names(**params: str | int) -> list[str]:
        response = await admin.get("/publishers", params=params)
        return [row["name"] for row in response.json()["items"]]

    assert await names(status="disabled") == ["off"]
    assert await names(q="PUB-3") == ["pub-3"]
    assert await names(q="off 科技") == ["off"]
    assert await names(q="pub_") == []
    first = (await admin.get("/publishers", params={"limit": 4})).json()
    rest = await names(limit=4, cursor=first["next_cursor"])
    assert [row["name"] for row in first["items"]] + rest == [
        "off",
        *(f"pub-{index}" for index in reversed(range(5))),
    ]


async def test_create_also_invites_the_first_owner(api: StoreApi, admin: httpx.AsyncClient) -> None:
    response = await admin.post("/publishers", json=CREATE)
    assert response.status_code == 201
    body = response.json()
    assert (body["publisher"]["name"], body["publisher"]["status"]) == ("acme", "active")
    assert (body["publisher"]["is_new"], body["publisher"]["member_count"]) == (True, 0)
    invitation = body["invitation"]
    assert (invitation["email"], invitation["role"]) == ("boss@acme.test", "owner")
    token = invitation["url"].rpartition("/")[2]

    created, invited = [
        (await audit_rows(api.db, action))[0] for action in ("publisher.create", "member.invite")
    ]
    assert created.target_id == invited.target_id is not None
    assert created.summary == {"name": "acme", "owner_email": "boss@acme.test"}
    assert token not in repr([created.summary, invited.summary])

    accept = {"display_name": "老板", "password": "test-secret-value-01"}
    joined = await api.anonymous().post(f"/invitations/{token}/accept", json=accept)
    assert joined.status_code == 204
    listed = (await admin.get("/publishers", params={"q": "acme"})).json()["items"]
    assert listed[0]["member_count"] == 1


async def test_create_refuses_a_taken_name_or_email_and_leaves_nothing(
    api: StoreApi, admin: httpx.AsyncClient
) -> None:
    async with api.db() as session, session.begin():
        owner = await add_member(session, await add_publisher(session, "taken", namespaces=()))
    same_name = await admin.post("/publishers", json=CREATE | {"name": "taken"})
    assert (same_name.status_code, same_name.json()["code"]) == (409, "PUBLISHER_EXISTS")
    same_email = await admin.post("/publishers", json=CREATE | {"owner_email": owner.email})
    assert (same_email.status_code, same_email.json()["code"]) == (409, "EMAIL_TAKEN")
    assert await audit_brief(api.db, "publisher.create") == [
        ("denied", "PUBLISHER_EXISTS"),
        ("denied", "EMAIL_TAKEN"),
    ]
    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(PublisherTable)) == 1
        invited = select(func.count()).select_from(PublisherInvitationTable)
        assert await session.scalar(invited) == 0


async def test_the_same_name_created_twice_at_once(api: StoreApi, admin: httpx.AsyncClient) -> None:
    bodies = [CREATE | {"owner_email": f"boss-{index}@acme.test"} for index in range(4)]
    responses = await asyncio.gather(*(admin.post("/publishers", json=body) for body in bodies))
    assert sorted(response.status_code for response in responses) == [201, 409, 409, 409]


@pytest.mark.parametrize(
    "change",
    [{"name": "Acme"}, {"name": "a--b"}, {"name": "a\n"}, {"display_name": " "}],
)
async def test_create_validates_names(admin: httpx.AsyncClient, change: dict[str, str]) -> None:
    response = await admin.post("/publishers", json=CREATE | change)
    assert (response.status_code, response.json()["code"]) == (422, "VALIDATION_ERROR")


async def test_update_renames_disables_and_audits_only_changes(
    api: StoreApi, admin: httpx.AsyncClient
) -> None:
    async with api.db() as session, session.begin():
        publisher = await add_publisher(session)
    path = "/publishers/example"
    renamed = await admin.patch(path, json={"display_name": "新名字"})
    assert (renamed.status_code, renamed.json()["display_name"]) == (200, "新名字")
    for body in ({}, {"display_name": "新名字"}, {"status": "active"}, {"status": None}):
        assert (await admin.patch(path, json=body)).status_code == 200
    disabled = await admin.patch(path, json={"status": "disabled"})
    assert (disabled.json()["status"], disabled.json()["display_name"]) == ("disabled", "新名字")
    await admin.patch(path, json={"status": "active"})

    rows = await audit_rows(api.db)
    assert [row.action for row in rows] == [
        "publisher.update",
        "publisher.disable",
        "publisher.enable",
    ]
    assert {row.target_id for row in rows} == {publisher.id}
    assert rows[0].summary == {"display_name": "新名字", "previous": "example 科技"}


async def test_detail_is_the_same_as_the_list_item(api: StoreApi, admin: httpx.AsyncClient) -> None:
    await _seed(api, 2)
    for item in (await admin.get("/publishers")).json()["items"]:
        assert (await admin.get(f"/publishers/{item['name']}")).json() == item


async def test_unknown_publisher_is_404_for_admins(admin: httpx.AsyncClient) -> None:
    calls = [
        ("GET", "/publishers/unknown", None),
        ("PATCH", "/publishers/unknown", {}),
        ("GET", "/publishers/unknown/members", None),
        ("GET", "/publishers/unknown/namespaces", None),
        ("POST", "/publishers/unknown/namespaces", {"namespace": "com.example"}),
        ("POST", "/publishers/unknown/invitations", {"email": "a@b.test", "role": "owner"}),
        ("DELETE", "/publishers/unknown/invitations/inv_x", None),
    ]
    for method, path, body in calls:
        response = await admin.request(method, path, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "PUBLISHER_NOT_FOUND")


async def test_only_admins_manage_publishers(api: StoreApi) -> None:
    async with api.db() as session, session.begin():
        reviewer = await add_staff(session)
        owner = await add_member(session, await add_publisher(session))
    for account in (reviewer, owner):
        caller = await api.sign_in(account)
        for method, path, body in (
            ("GET", "/publishers", None),
            ("GET", "/publishers/example", None),
            ("POST", "/publishers", CREATE),
            ("PATCH", "/publishers/example", {"status": "disabled"}),
        ):
            response = await caller.request(method, path, json=body)
            assert (response.status_code, response.json()["code"]) == (403, "PERMISSION_DENIED")
    async with api.db() as session:
        assert await session.scalar(select(PublisherTable.status)) == "active"
        assert await session.scalar(select(func.count()).select_from(StoreAccountTable)) == 2


@pytest.mark.parametrize("path", ["/publishers?q=a%00", "/publishers/a%00b/members"])
async def test_nul_in_the_url_is_a_validation_error(admin: httpx.AsyncClient, path: str) -> None:
    """数据库存不了 NUL，不挡的话是 500。"""
    response = await admin.get(path)
    assert (response.status_code, response.json()["code"]) == (422, "VALIDATION_ERROR")
