"""从签名仓库装包：同步、目录、下载、校验、安装连起来走一遍（docs/design/store-v1.md 14.2）。

仓库、签名、下载和数据库是真的，运行环境和对象存储是替身。安装本身的各种情况见
test_toolhub_package_install_pg.py。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.utils import utcnow
from app.toolhub.packages.ports import RuntimeEnvironment
from app.toolhub.store_client.reset import reset_trust
from app.toolhub.store_client.sync import SyncOutcome
from app.toolhub.tables import InstalledToolTable
from tests.helpers.agentpkg import SamplePackage, flip_byte, function_package
from tests.helpers.store_scene import StoreApi, StoreScene, store_api
from tests.helpers.toolhub_admin_app import API
from tests.helpers.toolhub_package_support import PYTHON
from tests.helpers.tuf_repo import serve_store

pytestmark = pytest.mark.integration

TOOLS = f"{API}/tools"
PERMISSIONS = ("tool.read", "tool.manage", "tool.install")
V1 = function_package("1.0.0", permissions={"network": ["api.example.com"]})
V2 = function_package("1.1.0")


@pytest.fixture
async def scene(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings, tmp_path: Path
) -> AsyncIterator[StoreScene]:
    with serve_store() as store:
        store.repo.publish(V1)
        yield StoreScene(store, store.settings(test_settings, tmp_path), pg_session_factory)


@pytest.fixture
async def api(scene: StoreScene) -> AsyncIterator[StoreApi]:
    async with store_api(scene, permissions=PERMISSIONS) as api:
        yield api


async def _install(api: StoreApi, package: SamplePackage) -> httpx.Response:
    """权限摘要值用版本详情里显示的那个，和管理员在页面上确认的一样。"""
    path = f"/packages/{package.id}/versions/{package.version}"
    shown = (await api.get(path)).json()
    body = {
        "package_id": package.id,
        "version": package.version,
        "permissions_sha256": shown["permissions_sha256"],
    }
    return await api.client.post(f"{TOOLS}/install", json=body)


async def _change(api: StoreApi, tool_id: str, action: str, to: SamplePackage) -> tuple[int, Any]:
    url = f"{TOOLS}/{tool_id}/package/{action}"
    response = await api.client.post(url, json=to.change_body())
    body = response.json()
    return response.status_code, body.get("code") or body["status"]


async def _nothing_installed(scene: StoreScene, api: StoreApi) -> None:
    assert await scene.rows(InstalledToolTable) == []
    assert api.archives.objects == {}


async def test_install_what_the_catalog_shows(scene: StoreScene, api: StoreApi) -> None:
    await scene.sync()
    response = await _install(api, V1)
    assert response.status_code == HTTPStatus.CREATED, response.text
    tool = await scene.tool(response.json()["id"])
    assert (tool.package_id, tool.package_version, tool.sha256) == (V1.id, "1.0.0", V1.sha256)
    assert list(api.archives.objects.values()) == [V1.data]
    [item] = (await api.get("/packages")).json()["items"]
    assert item["installed"] == {"tool_id": tool.id, "version": "1.0.0"}


async def test_changed_artifact_is_not_installed(scene: StoreScene, api: StoreApi) -> None:
    """仓库的存储里改了一个字节：和签名索引对不上，什么都不写，记一条失败审计。"""
    await scene.sync()
    location = scene.repo.target_file(V1.target_path)
    scene.repo.files[location] = flip_byte(scene.repo.files[location])
    response = await _install(api, V1)
    assert (response.status_code, response.json()["code"]) == (
        HTTPStatus.CONFLICT,
        "PACKAGE_VERIFICATION_FAILED",
    )
    await _nothing_installed(scene, api)
    [audit] = [row for row in await scene.audits() if row.action == "toolhub.package.install"]
    assert (audit.outcome, audit.summary["package_id"]) == ("failure", V1.id)


async def test_expired_index_blocks_installs_until_it_is_renewed(
    scene: StoreScene, api: StoreApi
) -> None:
    """仓库停在旧的签名上（冻结）：过期以后不能安装；重新签了、同步成功就能装。"""
    await scene.sync()
    past = utcnow() - timedelta(minutes=1)
    await scene.set_state(expires_at=past)
    scene.repo.sign_timestamp(expires=past)
    assert await scene.sync() == SyncOutcome.FAILED
    response = await _install(api, V1)
    assert (response.status_code, response.json()["code"]) == (
        HTTPStatus.CONFLICT,
        "STORE_INDEX_STALE",
    )
    await _nothing_installed(scene, api)

    scene.repo.sign_timestamp()
    assert await scene.sync() == SyncOutcome.SUCCEEDED
    assert (await _install(api, V1)).status_code == HTTPStatus.CREATED


async def test_trust_is_reset_just_before_the_download(
    scene: StoreScene, api: StoreApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """查过目录、还没下载的时候执行了 store reset-trust：和过期一样，要先同步成功。"""
    await scene.sync()

    async def reset_meanwhile() -> tuple[RuntimeEnvironment, ...]:
        await reset_trust(scene.factory)
        return (PYTHON,)

    monkeypatch.setattr(api.app.state.toolhub_packages.runtimes, "environments", reset_meanwhile)
    response = await _install(api, V1)
    assert (response.status_code, response.json()["code"]) == (
        HTTPStatus.CONFLICT,
        "STORE_INDEX_STALE",
    )
    await _nothing_installed(scene, api)


async def test_revoked_tool_recovers_by_upgrading(scene: StoreScene, api: StoreApi) -> None:
    """升级到没被吊销的版本以后是停用，由管理员启用；吊销了的切换不回去。"""
    await scene.sync()
    tool_id = (await _install(api, V1)).json()["id"]
    assert (await api.client.post(f"{TOOLS}/{tool_id}/enable")).json()["status"] == "enabled"

    scene.repo.publish(V2)
    scene.repo.revoke(V1)
    await scene.sync()
    refused = await api.client.post(f"{TOOLS}/{tool_id}/enable")
    assert ((await scene.tool(tool_id)).status, refused.status_code) == (
        "revoked",
        HTTPStatus.CONFLICT,
    )

    assert await _change(api, tool_id, "upgrade", V2) == (HTTPStatus.OK, "disabled")
    assert await scene.versions(tool_id) == {"1.0.0": "revoked", "1.1.0": "current"}
    assert await _change(api, tool_id, "activate", V1) == (
        HTTPStatus.CONFLICT,
        "PACKAGE_VERSION_REVOKED",
    )
    await scene.sync()  # 旧版本已经标过，再同步也不会又把工具停掉
    assert (await scene.tool(tool_id)).status == "disabled"
