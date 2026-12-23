"""同步状态和「立即同步」的接口（docs/design/store-v1.md 6.2、6.4、6.5、7.7），真实 PostgreSQL。

- 状态：同步过没有、成没成功、过没过期、正不正在跑；失败的说明里没有仓库的地址；
- 最近 30 天内装过的版本被吊销的，最多 5 条，卸载了的不算；
- 「立即同步」只投递任务，正在跑时不再投递；没启用仓库时整组接口都是 404。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.utils import utcnow
from app.toolhub.store_client.sync import SyncOutcome
from app.toolhub.tables import InstalledToolTable
from tests.helpers.agentpkg import SamplePackage, function_package
from tests.helpers.store_scene import StoreApi, StoreScene, store_api
from tests.helpers.tuf_repo import serve_store

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

SYNC_TASK = "app.toolhub.tasks.sync_store"
WAIT_SECONDS = 10
PATHS = ("/status", "/packages", "/packages/a.b/c", "/packages/a.b/c/versions/1.0.0")


@pytest.fixture
async def scene(
    pg_session_factory: Factory, test_settings: Settings, tmp_path: Path
) -> AsyncIterator[StoreScene]:
    with serve_store() as store:
        settings = store.settings(test_settings, tmp_path, toolhub_store_web_url="https://s.test")
        yield StoreScene(store, settings, pg_session_factory)


@pytest.fixture
async def api(scene: StoreScene) -> AsyncIterator[StoreApi]:
    async with store_api(scene) as api:
        yield api


async def _status(api: StoreApi) -> dict[str, Any]:
    response = await api.get("/status")
    assert response.status_code == HTTPStatus.OK, response.text
    body: dict[str, Any] = response.json()
    return body


def _time(status: dict[str, Any], name: str) -> datetime:
    return datetime.fromisoformat(status[name])


# ---------------------------------------------------------------- 状态


async def test_status_before_the_first_sync(api: StoreApi) -> None:
    assert await _status(api) == {
        "health": "never",
        "syncing": False,
        "last_attempt_at": None,
        "last_success_at": None,
        "expires_at": None,
        "last_error_code": None,
        "last_error_message": None,
        "recent_revocations": [],
        "web_url": "https://s.test",
    }


async def test_status_follows_the_syncs(scene: StoreScene, api: StoreApi) -> None:
    """失败后目录照用，成功的时间不变；元数据过期以后报 expired，恢复同步后回到 ok。"""
    await scene.sync()
    first = await _status(api)
    assert (first["health"], first["last_error_code"]) == ("ok", None)
    # 尝试记的是开始的时间，成功记的是写回的时间
    assert _time(first, "last_attempt_at") <= _time(first, "last_success_at") <= utcnow()
    assert _time(first, "expires_at") > utcnow()

    files, scene.repo.files = scene.repo.files, {}
    await scene.sync()
    failed = await _status(api)
    assert (failed["health"], failed["last_error_code"]) == ("failed", "STORE_UNREACHABLE")
    assert failed["last_error_message"] == "仓库返回 HTTP 404"
    assert failed["last_success_at"] == first["last_success_at"]
    assert _time(failed, "last_attempt_at") > _time(first, "last_attempt_at")

    await scene.set_state(expires_at=utcnow())
    assert (await _status(api))["health"] == "expired"

    scene.repo.files = files
    await scene.sync()
    recovered = await _status(api)
    assert (recovered["health"], recovered["last_error_message"]) == ("ok", None)


async def test_syncing_while_a_sync_runs(scene: StoreScene, api: StoreApi) -> None:
    scene.store.hold()
    running = asyncio.create_task(scene.sync())
    await scene.store.wait_held()
    during = await _status(api)
    scene.store.resume()
    assert await asyncio.wait_for(running, WAIT_SECONDS) == SyncOutcome.SUCCEEDED
    assert (during["syncing"], (await _status(api))["syncing"]) == (True, False)


# ---------------------------------------------------------------- 最近的吊销


def _numbered(number: int, version: str = "1.0.0") -> SamplePackage:
    return function_package(
        version, package_id=f"com.example/tool-{number}", displayName=f"工具 {number}"
    )


async def test_recent_revocations(scene: StoreScene, api: StoreApi) -> None:
    """最近吊销的在前，只给 5 条；31 天前的、没装过的不算。"""
    installed = [await scene.install(_numbered(number)) for number in range(7)]
    scene.repo.revoke(*(_numbered(number) for number in range(8)))
    now = utcnow().replace(microsecond=0)
    ages = [timedelta(hours=number) for number in range(6)] + [timedelta(days=31), timedelta(0)]
    for item, age in zip(scene.repo.revocations, ages, strict=True):
        item["revokedAt"] = (now - age).strftime("%Y-%m-%dT%H:%M:%SZ")
    scene.repo.release()
    await scene.sync()

    recent = (await _status(api))["recent_revocations"]
    assert [item["tool_id"] for item in recent] == [tool.id for tool in installed[:5]]
    first = recent[0]
    assert datetime.fromisoformat(first.pop("revoked_at")) == now
    assert first == {
        "tool_id": installed[0].id,
        "tool_name": installed[0].name,
        "version": "1.0.0",
        "current": True,
        "reason": "malicious",
        "note": "测试里吊销的",
    }


async def test_revoked_retained_version_until_uninstalled(scene: StoreScene, api: StoreApi) -> None:
    """只是保留着的旧版本：标明不是当前版本；工具卸载以后不再列。"""
    tool = await scene.install(_numbered(1, "1.1.0"), _numbered(1))
    scene.repo.revoke(_numbered(1), note="")
    await scene.sync()
    [item] = (await _status(api))["recent_revocations"]
    assert (item["version"], item["current"], item["note"]) == ("1.0.0", False, None)

    async with scene.factory() as session:
        await session.execute(delete(InstalledToolTable).where(InstalledToolTable.id == tool.id))
        await session.commit()
    assert (await _status(api))["recent_revocations"] == []


# ---------------------------------------------------------------- 立即同步


async def test_sync_is_dispatched(api: StoreApi) -> None:
    response = await api.post_sync()
    assert (response.status_code, response.json()["syncing"]) == (HTTPStatus.ACCEPTED, True)
    assert api.queue.sent == [(SYNC_TASK, {"force": True})]


async def test_running_sync_is_not_dispatched_again(scene: StoreScene, api: StoreApi) -> None:
    scene.store.hold()
    running = asyncio.create_task(scene.sync())
    await scene.store.wait_held()
    response = await api.post_sync()
    scene.store.resume()
    await asyncio.wait_for(running, WAIT_SECONDS)
    assert (response.status_code, response.json()["syncing"]) == (HTTPStatus.ACCEPTED, True)
    assert api.queue.sent == []


async def test_dispatch_failure_is_reported(api: StoreApi) -> None:
    """消息队列连不上时不能说「正在同步」。"""
    api.queue.accepts = False
    response = await api.post_sync()
    assert (response.status_code, response.json()["code"]) == (
        HTTPStatus.SERVICE_UNAVAILABLE,
        "STORE_SYNC_UNAVAILABLE",
    )


# ---------------------------------------------------------------- 权限、没启用


async def test_reader_cannot_start_a_sync(scene: StoreScene) -> None:
    async with store_api(scene, permissions=["tool.read"]) as api:
        assert (await api.get("/status")).status_code == HTTPStatus.OK
        assert (await api.post_sync()).status_code == HTTPStatus.FORBIDDEN
        assert api.queue.sent == []


async def test_disabled_store_answers_not_found(
    pg_session_factory: Factory, scene: StoreScene
) -> None:
    settings = scene.settings.model_copy(update={"toolhub_store_enabled": False})
    async with store_api(StoreScene(scene.store, settings, pg_session_factory)) as api:
        answers = [await api.get(path) for path in PATHS] + [await api.post_sync()]
        assert {(item.status_code, item.json()["code"]) for item in answers} == {
            (HTTPStatus.NOT_FOUND, "STORE_NOT_ENABLED")
        }
        assert api.queue.sent == []
