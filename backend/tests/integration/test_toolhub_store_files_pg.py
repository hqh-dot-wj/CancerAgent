"""README、图标的接口（docs/design/store-v1.md 7.7），真实 PostgreSQL、本机的签名仓库。

- 由平台下载，和签名索引里的长度、sha256 对得上才返回；下载时不占数据库连接；
- 连不上仓库、校验没过、签名索引还没同步时报清楚是哪一种，不带仓库的地址。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.pool import QueuePool

from app.core.config import Settings
from app.toolhub.packages.rules.limits import ICON_MAX_BYTES, README_MAX_BYTES
from app.toolhub.store_client.reset import reset_trust
from tests.helpers.agentpkg import SamplePackage, flip_byte, function_package, png_icon
from tests.helpers.store_scene import StoreApi, StoreScene, store_api
from tests.helpers.tuf_repo import Reply, serve_store

pytestmark = pytest.mark.integration

README = "    text-tools count\n\n统计字数。\n"  # 开头是代码块：首尾的空白也要原样返回
ICON = png_icon()


def _package(version: str = "1.0.0", **files: str | bytes | None) -> SamplePackage:
    """README 和图标都有；files 用 readme=、icon= 换掉，None 是没有。"""
    contents = {"README.md": files.get("readme", README), "icon.png": files.get("icon", ICON)}
    return function_package(version, files=contents)


@pytest.fixture
async def scene(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings, tmp_path: Path
) -> AsyncIterator[StoreScene]:
    with serve_store() as store:
        yield StoreScene(store, store.settings(test_settings, tmp_path), pg_session_factory)


@pytest.fixture
async def api(scene: StoreScene) -> AsyncIterator[StoreApi]:
    async with store_api(scene) as api:
        yield api


def _path(package: SamplePackage, name: str) -> str:
    return f"/packages/{package.id}/versions/{package.version}/{name}"


def _refused(response: httpx.Response, scene: StoreScene) -> tuple[int, str, str | None]:
    """错误里不能有仓库的地址。"""
    assert scene.store.url not in response.text
    assert "127.0.0.1" not in response.text
    body = response.json()
    return response.status_code, body["code"], body.get("detail")


async def test_readme_and_icon(scene: StoreScene, api: StoreApi) -> None:
    package = _package()
    scene.repo.publish(package)
    await scene.sync()
    readme = await api.get(_path(package, "readme"))
    assert (readme.status_code, readme.json()) == (HTTPStatus.OK, {"text": README})

    icon = await api.get(_path(package, "icon"))
    assert (icon.status_code, icon.content) == (HTTPStatus.OK, ICON)
    assert icon.headers["content-type"] == "image/png"
    assert icon.headers["cache-control"] == "private, max-age=86400, immutable"
    signed = scene.repo.targets[package.sibling_target("icon.png")]
    assert icon.headers["etag"] == f'"{signed.hashes["sha256"]}"'


async def test_missing_files(scene: StoreScene, api: StoreApi) -> None:
    package = _package(readme=None, icon=None)
    scene.repo.publish(package)
    await scene.sync()
    scene.store.requests.clear()
    for name in ("readme", "icon"):
        found = _refused(await api.get(_path(package, name)), scene)
        assert found[:2] == (HTTPStatus.NOT_FOUND, "PACKAGE_FILE_NOT_FOUND")
    assert scene.store.requests == []


@pytest.mark.parametrize(("name", "file"), [("readme", "README.md"), ("icon", "icon.png")])
@pytest.mark.parametrize(
    "change",
    [lambda data: flip_byte(data, len(data) // 2), lambda data: data + b"x", lambda data: b""],
    ids=["one-byte", "longer", "empty"],
)
async def test_changed_file_is_not_returned(
    scene: StoreScene, api: StoreApi, name: str, file: str, change: Any
) -> None:
    """仓库的存储被改过：内容和签名索引对不上，一个字节都不返回给浏览器。"""
    package = _package()
    scene.repo.publish(package)
    await scene.sync()
    location = scene.repo.target_file(package.sibling_target(file))
    scene.repo.files[location] = change(scene.repo.files[location])
    assert _refused(await api.get(_path(package, name)), scene) == (
        HTTPStatus.CONFLICT,
        "PACKAGE_VERIFICATION_FAILED",
        "下载的内容和签名索引里的长度、sha256 不符",
    )


@pytest.mark.parametrize(
    ("package", "name", "detail"),
    [
        (_package(readme=b"\xff\xfe\x00"), "readme", "README 不是 UTF-8 文本"),
        (_package(icon=b"<svg xmlns='http://www.w3.org/2000/svg'/>"), "icon", "图标不是 PNG 图片"),
    ],
    ids=["readme", "icon"],
)
async def test_signed_files_of_the_wrong_kind(
    scene: StoreScene, api: StoreApi, package: SamplePackage, name: str, detail: str
) -> None:
    """签名对，但不是说好的格式：图标直接给浏览器显示，只放行 PNG。"""
    scene.repo.publish(package)
    await scene.sync()
    assert _refused(await api.get(_path(package, name)), scene) == (
        HTTPStatus.CONFLICT,
        "PACKAGE_VERIFICATION_FAILED",
        detail,
    )


async def test_oversized_files_are_not_downloaded(scene: StoreScene, api: StoreApi) -> None:
    package = _package(readme="a" * (README_MAX_BYTES + 1), icon=ICON + bytes(ICON_MAX_BYTES))
    scene.repo.publish(package)
    await scene.sync()
    scene.store.requests.clear()
    for name in ("readme", "icon"):
        status, code, detail = _refused(await api.get(_path(package, name)), scene)
        assert (status, code) == (HTTPStatus.CONFLICT, "PACKAGE_VERIFICATION_FAILED")
        assert "超过上限" in str(detail)
    assert scene.store.requests == []


@pytest.mark.parametrize(
    "reply",
    [Reply(500), Reply(404), Reply(302, {"Location": "http://elsewhere.test/icon.png"}), None],
    ids=["server-error", "not-found", "redirect", "down"],
)
async def test_unreachable_store(scene: StoreScene, api: StoreApi, reply: Reply | None) -> None:
    package = _package()
    scene.repo.publish(package)
    await scene.sync()
    if reply is None:
        scene.store.close()
    else:
        location = scene.repo.target_file(package.sibling_target("README.md"))
        scene.store.overrides[location] = reply
    found = _refused(await api.get(_path(package, "readme")), scene)
    assert found[:2] == (HTTPStatus.BAD_GATEWAY, "STORE_UNREACHABLE")


async def test_downloads_follow_the_newly_synced_index(scene: StoreScene, api: StoreApi) -> None:
    """解析过的签名索引留在进程里；同步过以后要用新的一份。"""
    old, new = _package(), _package("1.1.0", readme="# 新的说明\n")
    scene.repo.publish(old)
    await scene.sync()
    assert (await api.get(_path(old, "readme"))).json() == {"text": README}
    scene.repo.publish(new)
    await scene.sync()
    assert (await api.get(_path(new, "readme"))).json() == {"text": "# 新的说明\n"}


async def test_files_wait_for_a_sync_after_reset_trust(scene: StoreScene, api: StoreApi) -> None:
    """清掉信任以后目录还在，但没有签名索引可以核对：说的是目录要先同步，不是文件有问题。"""
    package = _package()
    scene.repo.publish(package)
    await scene.sync()
    await reset_trust(scene.factory)
    scene.store.requests.clear()
    for name in ("readme", "icon"):
        found = _refused(await api.get(_path(package, name)), scene)
        assert found[:2] == (HTTPStatus.CONFLICT, "STORE_INDEX_STALE")
    assert scene.store.requests == []

    await scene.sync()
    assert (await api.get(_path(package, "readme"))).json() == {"text": README}
    assert (await api.get(_path(package, "icon"))).content == ICON


async def test_slow_downloads_hold_no_database_connection(
    scene: StoreScene, api: StoreApi, pg_engine: AsyncEngine
) -> None:
    """目录页同时取几十个图标，仓库慢的时候不能把连接池占满。"""
    package = _package()
    scene.repo.publish(package)
    await scene.sync()
    pool = pg_engine.pool
    assert isinstance(pool, QueuePool)
    scene.store.hold()
    slow = [asyncio.create_task(api.get(_path(package, "icon"))) for _ in range(3)]
    await scene.store.wait_held(3)
    in_use = pool.checkedout()
    scene.store.resume()
    assert in_use == 0
    assert [item.status_code for item in await asyncio.gather(*slow)] == [HTTPStatus.OK] * 3
