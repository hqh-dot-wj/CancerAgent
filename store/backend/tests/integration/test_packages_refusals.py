"""被拒绝的写操作（docs/design/store-v1.md 4.10）：审计另开事务，但一个请求始终只占一个数据库连接。

占着两个的话，并发的拒绝会互相等连接，把连接池耗光。这里连接池只有一个连接，占两个就会卡住。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import httpx
import pytest

from app.config import StoreSettings
from app.enums import VersionStatus
from tests.conftest import StoreApi, make_settings
from tests.support.packages import FUNCTION_ID, function_package
from tests.support.stage import Stage, set_stage
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration
TIMEOUT_SECONDS = 10
VERSION_URL = f"/packages/{FUNCTION_ID}/versions/1.0.0"


@pytest.fixture
def settings(pg_url: str) -> StoreSettings:
    return make_settings(database_url=pg_url, db_pool_size=1, db_max_overflow=0)


@pytest.fixture
async def stage(api: StoreApi) -> Stage:
    return await set_stage(api)


def _upload(client: httpx.AsyncClient, *parts: bytes) -> Awaitable[httpx.Response]:
    files = [("file", ("a.agentpkg", part)) for part in parts]
    return client.post("/packages/uploads", files=files)


CASES: dict[str, tuple[str, Callable[[Stage, str], Awaitable[httpx.Response]]]] = {
    "VERSION_EXISTS": (
        "version.upload",
        lambda stage, _: _upload(stage.owner.http, function_package()),
    ),
    "VALIDATION_ERROR": (
        "version.upload",
        lambda stage, _: _upload(stage.owner.http, b"1", b"2"),
    ),
    "VERSION_STATUS_INVALID": (
        "version.withdraw",
        lambda stage, _: stage.owner.http.post(f"{VERSION_URL}/withdraw"),
    ),
    "REVIEW_NOT_CLAIMED": (
        "version.reject",
        lambda stage, version_id: stage.reviewer.http.post(
            f"/reviews/{version_id}/reject", json={"comment": "测试"}
        ),
    ),
    "PACKAGE_NOT_FOUND": (
        "package.revoke",
        lambda stage, _: stage.reviewer.http.post(
            "/packages/com.example/missing/revoke", json={"reason": "other", "note": "测试"}
        ),
    ),
}


@pytest.mark.parametrize("code", CASES)
async def test_refusals_never_hold_two_connections(stage: Stage, code: str) -> None:
    async with stage.api.db() as session, session.begin():
        package = await add_package(session, stage.publisher)
        version = await add_version(session, package, status=VersionStatus.IN_REVIEW)
    action, call = CASES[code]
    async with asyncio.timeout(TIMEOUT_SECONDS):
        responses = await asyncio.gather(*[call(stage, version.id) for _ in range(3)])
    assert [response.json()["code"] for response in responses] == [code] * 3
    events = await stage.events(action)
    assert [(event.outcome, event.error_code) for event in events] == [("denied", code)] * 3
