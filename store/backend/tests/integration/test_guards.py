"""登录和权限的守卫（docs/design/store-v1.md 4.2 的权限表）：直接测守卫，不依赖业务接口。"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import APIRouter
from sqlalchemy import select

from app.accounts.deps import (
    Account,
    AdminAccount,
    MemberAccount,
    OwnerAccount,
    OwnerOrAdmin,
    StaffAccount,
)
from app.api import API_PREFIX
from app.audit import StoreAuditEventTable
from app.enums import MemberRole, StaffRole
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher, add_staff

pytestmark = [pytest.mark.integration, pytest.mark.security]

probe = APIRouter(prefix=f"{API_PREFIX}/_probe")


@probe.get("/any")
async def _any(account: Account) -> str:
    return account.id


@probe.get("/staff")
async def _staff(account: StaffAccount) -> str:
    return account.id


@probe.get("/admin")
async def _admin(account: AdminAccount) -> str:
    return account.id


@probe.get("/member/{name}")
async def _member(name: str, account: MemberAccount) -> str:
    return account.id


@probe.get("/owner/{name}")
async def _owner(name: str, account: OwnerAccount) -> str:
    return account.id


@probe.get("/owner-or-admin/{name}")
async def _owner_or_admin(name: str, account: OwnerOrAdmin) -> str:
    return account.id


PATHS = ("any", "staff", "admin", "member/alpha", "owner/alpha", "owner-or-admin/alpha")
# 按 PATHS 的顺序
EXPECTED = {
    "admin": (200, 200, 200, 404, 404, 200),
    "reviewer": (200, 200, 403, 404, 404, 404),
    "owner": (200, 403, 403, 200, 200, 200),
    "member": (200, 403, 403, 200, 403, 403),
    "stranger": (200, 403, 403, 404, 404, 404),
}


@pytest.fixture
async def callers(api: StoreApi) -> AsyncIterator[dict[str, httpx.AsyncClient]]:
    api.app.include_router(probe)
    async with api.db() as session, session.begin():
        alpha = await add_publisher(session, "alpha", namespaces=("test.alpha",))
        beta = await add_publisher(session, "beta", namespaces=("test.beta",))
        accounts = {
            "admin": await add_staff(session, StaffRole.ADMIN),
            "reviewer": await add_staff(session),
            "owner": await add_member(session, alpha),
            "member": await add_member(session, alpha, MemberRole.MEMBER),
            "stranger": await add_member(session, beta),
        }
    yield {name: await api.sign_in(account) for name, account in accounts.items()}


async def test_permission_table(callers: dict[str, httpx.AsyncClient]) -> None:
    actual = {
        name: tuple([(await client.get(f"/_probe/{path}")).status_code for path in PATHS])
        for name, client in callers.items()
    }
    assert actual == EXPECTED


async def test_denials_are_audited(api: StoreApi, callers: dict[str, httpx.AsyncClient]) -> None:
    response = await callers["member"].get("/_probe/owner/alpha")
    assert response.json()["code"] == "PERMISSION_DENIED"
    async with api.db() as session:
        event = (await session.scalars(select(StoreAuditEventTable))).one()
    assert (event.action, event.outcome) == ("access.denied", "denied")
    assert event.error_code == "PERMISSION_DENIED"
    assert event.target_id == f"GET {API_PREFIX}/_probe/owner/alpha"
    assert event.ip == "203.0.113.10"


async def test_anonymous_and_staff_without_totp_are_401(
    api: StoreApi, callers: dict[str, httpx.AsyncClient]
) -> None:
    _ = callers
    async with api.db() as session, session.begin():
        unbound = await add_staff(session, StaffRole.ADMIN, totp=False)
    for client in (api.anonymous(), api.anonymous(store_session="x"), await api.sign_in(unbound)):
        response = await client.get("/_probe/any")
        assert response.status_code == 401
        assert response.json()["code"] == "UNAUTHENTICATED"
