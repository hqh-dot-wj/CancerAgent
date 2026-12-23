"""后台查仓库目录的接口（docs/design/store-v1.md 6.3、7.7），真实 PostgreSQL，目录由真的同步写进来。

- 列表只有有正式版的包，最近更新的在前；名称和包 ID 包含匹配，% 和 _ 按字面；翻页不重不漏；
- 详情里版本按 SemVer 排，撤回的还在，吊销的没有；
- 一个版本带着现在不能装的原因，和当前安装的版本比权限变化。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.pagination import CursorPayload, encode_cursor
from app.core.utils import utcnow
from tests.helpers.agentpkg import SamplePackage, function_package, png_icon, skill_package
from tests.helpers.store_scene import StoreApi, StoreScene, store_api
from tests.helpers.tuf_repo import serve_store

pytestmark = pytest.mark.integration

TEXT = "com.example/text-tools"
WEB_URL = "https://store.test"
ONLINE = {"permissions": {"network": ["api.example.com"]}}


@pytest.fixture
async def scene(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings, tmp_path: Path
) -> AsyncIterator[StoreScene]:
    with serve_store() as store:
        settings = store.settings(test_settings, tmp_path, toolhub_store_web_url=f"{WEB_URL}/")
        yield StoreScene(store, settings, pg_session_factory)


@pytest.fixture
async def api(scene: StoreScene) -> AsyncIterator[StoreApi]:
    async with store_api(scene) as api:
        yield api


def _named(name: str, display_name: str = "工具", **fields: Any) -> SamplePackage:
    return function_package(package_id=f"com.example/{name}", displayName=display_name, **fields)


async def _items(api: StoreApi, **params: Any) -> list[dict[str, Any]]:
    response = await api.get("/packages", **params)
    assert response.status_code == HTTPStatus.OK, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


async def _ids(api: StoreApi, **params: Any) -> list[str]:
    return [item["id"].removeprefix("com.example/") for item in await _items(api, **params)]


async def _body(api: StoreApi, path: str) -> dict[str, Any]:
    response = await api.get(path)
    assert response.status_code == HTTPStatus.OK, response.text
    body: dict[str, Any] = response.json()
    return body


async def _refused(api: StoreApi, path: str, code: str) -> None:
    response = await api.get(path)
    assert (response.status_code, response.json()["code"]) == (HTTPStatus.NOT_FOUND, code)


# ---------------------------------------------------------------- 列表


async def test_item_shows_the_latest_release(scene: StoreScene, api: StoreApi) -> None:
    """风险、图标取最新的正式版；撤回的、预发布的更高版本不算。"""
    scene.repo.publish(function_package("1.0.0", files={"icon.png": png_icon()}, **ONLINE))
    scene.repo.publish(function_package("1.1.0"))
    scene.repo.publish(function_package("2.0.0-rc.1"))
    scene.repo.withdraw(function_package("1.1.0"))
    await scene.sync()
    assert await _items(api) == [
        {
            "id": TEXT,
            "type": "function",
            "display_name": "文本工具",
            "summary": "统计字数、拆分段落",
            "publisher": {"name": "example", "display_name": "示例发布者"},
            "latest_version": "1.0.0",
            "risk": "L1",
            "updated_at": "2026-01-01T08:00:00Z",
            "has_icon": True,
            "installed": None,
            "update_available": False,
        }
    ]


async def test_recently_updated_packages_come_first(scene: StoreScene, api: StoreApi) -> None:
    """按任意一个版本的发布时间；时间一样的按包 ID 倒序。"""
    scene.repo.publish(_named("old"), publishedAt="2026-01-01T00:00:00Z")
    scene.repo.publish(_named("new"), publishedAt="2026-03-01T00:00:00Z")
    scene.repo.publish(_named("same-a"), _named("same-b"), publishedAt="2026-02-01T00:00:00Z")
    scene.repo.publish(_named("old", version="1.1.0-rc.1"), publishedAt="2026-04-01T00:00:00Z")
    await scene.sync()
    assert await _ids(api) == ["old", "new", "same-b", "same-a"]


async def test_packages_without_a_release_are_not_listed(scene: StoreScene, api: StoreApi) -> None:
    """只有预发布的、全都撤回的不进列表，知道包 ID 时还能打开；全都吊销的当作没有。"""
    preview, withdrawn, revoked = _named("preview", version="1.0.0-rc.1"), _named("w"), _named("r")
    scene.repo.publish(preview, withdrawn, revoked, _named("listed"))
    scene.repo.withdraw(withdrawn)
    scene.repo.revoke(revoked)
    await scene.sync()
    assert await _ids(api) == ["listed"]
    for package in (preview, withdrawn):
        detail = await _body(api, f"/packages/{package.id}")
        assert (detail["latest_version"], detail["risk"], detail["has_icon"]) == (None, None, False)
    await _refused(api, f"/packages/{revoked.id}", "STORE_PACKAGE_NOT_FOUND")


@pytest.mark.parametrize(
    ("installed", "update"),
    [("1.0.0", True), ("1.10.0", False), ("1.11.0-rc.1", False)],
    ids=["older", "same", "newer-preview"],
)
async def test_installed_version_and_update_mark(
    scene: StoreScene, api: StoreApi, installed: str, update: bool
) -> None:
    """版本号按 SemVer 比，不按文字比：1.10.0 高于 1.9.0。"""
    scene.repo.publish(function_package("1.9.0"), function_package("1.10.0"), _named("other"))
    await scene.sync()
    tool = await scene.install(function_package(installed))
    marks = {
        item["id"]: (item["installed"], item["update_available"]) for item in await _items(api)
    }
    assert marks == {
        TEXT: ({"tool_id": tool.id, "version": installed}, update),
        "com.example/other": (None, False),
    }


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("字数", ["words"]),
        ("  字数 ", ["words"]),
        ("WORDS", ["words"]),
        ("snake", ["under"]),
        ("%", ["percent"]),
        ("_", ["under"]),
        ("\\", ["slash"]),
        ("com.example/", ["words", "under", "slash", "percent"]),
        ("   ", ["words", "under", "slash", "percent"]),
        ("没有这个", []),
    ],
)
async def test_query_matches_names_literally(
    scene: StoreScene, api: StoreApi, query: str, found: list[str]
) -> None:
    """显示名或包 ID 里有就算，不分大小写；LIKE 的通配符没有特殊含义。"""
    scene.repo.publish(
        _named("words", "统计字数"),
        _named("under", "Snake_Case 转换"),
        _named("slash", "路径 a\\b"),
        _named("percent", "打 9% 折"),
    )
    await scene.sync()
    assert await _ids(api, q=query) == found


async def test_filters_combine(scene: StoreScene, api: StoreApi) -> None:
    scene.repo.publish(_named("plain"), _named("online", **ONLINE), skill_package())
    await scene.sync()
    assert await _ids(api, type="skill") == ["douyin-publisher"]
    assert await _ids(api, type="function") == ["plain", "online"]
    assert await _ids(api, risk="L1") == ["online"]
    assert await _ids(api, type="function", risk="L2") == []
    assert await _ids(api, type="function", risk="L0", q="plain") == ["plain"]


async def test_pages_cover_everything_once(scene: StoreScene, api: StoreApi) -> None:
    """更新时间一样的包跨页时靠包 ID 接上。"""
    names = ["a", "b", "c", "d", "e"]
    scene.repo.publish(*(_named(name) for name in names))
    await scene.sync()
    seen: list[str] = []
    sizes, params = [], {"limit": 2}
    for _ in range(3):
        page = (await api.get("/packages", **params)).json()
        seen += [item["id"].removeprefix("com.example/") for item in page["items"]]
        sizes.append((len(page["items"]), page["has_more"], page["total"]))
        params = {"limit": 2, "cursor": page["next_cursor"]}
    assert seen == names[::-1]
    assert sizes == [(2, True, 5), (2, True, 5), (1, False, 5)]
    assert page["next_cursor"] is None


@pytest.mark.parametrize(
    "cursor",
    ["garbage", encode_cursor(CursorPayload(sort_value="不是时间", id=TEXT))],
    ids=["garbage", "other-list"],
)
async def test_bad_cursor_is_refused(api: StoreApi, cursor: str) -> None:
    response = await api.get("/packages", cursor=cursor)
    assert (response.status_code, response.json()["code"]) == (
        HTTPStatus.BAD_REQUEST,
        "INVALID_CURSOR",
    )


# ---------------------------------------------------------------- 包


async def test_package_lists_versions_from_high_to_low(scene: StoreScene, api: StoreApi) -> None:
    withdrawn, revoked = function_package("1.0.0", **ONLINE), function_package("1.1.0")
    scene.repo.publish(function_package("1.9.0"), withdrawn, revoked, function_package("1.10.0"))
    scene.repo.publish(function_package("1.10.0-rc.1"))
    scene.repo.withdraw(withdrawn)
    scene.repo.revoke(revoked)
    await scene.sync()
    detail = await _body(api, f"/packages/{TEXT}")
    assert [
        (item["version"], item["status"], item["prerelease"], item["risk"])
        for item in detail["versions"]
    ] == [
        ("1.10.0", "published", False, "L0"),
        ("1.10.0-rc.1", "published", True, "L0"),
        ("1.9.0", "published", False, "L0"),
        ("1.0.0", "withdrawn", False, "L1"),
    ]
    assert detail["web_url"] == f"{WEB_URL}/packages/{TEXT}"
    assert detail["latest_version"] == "1.10.0"


async def test_unknown_package_and_versions(scene: StoreScene, api: StoreApi) -> None:
    """吊销的版本和从没有过的一样：不再给出它的内容。"""
    revoked = function_package("1.1.0", files={"README.md": "# 用法\n", "icon.png": png_icon()})
    scene.repo.publish(function_package("1.0.0"), revoked)
    scene.repo.revoke(revoked)
    await scene.sync()
    await _refused(api, "/packages/com.example/missing", "STORE_PACKAGE_NOT_FOUND")
    for version in ("1.1.0", "9.9.9"):
        for suffix in ("", "/readme", "/icon"):
            path = f"/packages/{TEXT}/versions/{version}{suffix}"
            await _refused(api, path, "STORE_VERSION_NOT_FOUND")


# ---------------------------------------------------------------- 一个版本


async def test_version_detail(scene: StoreScene, api: StoreApi) -> None:
    """大小、sha256 取签名索引里的，安装前看到的权限摘要值就是安装要带回来的那个。"""
    package = function_package("1.0.0", files={"README.md": "# 用法\n"}, **ONLINE)
    scene.repo.publish(package)
    await scene.sync()
    assert await _body(api, f"/packages/{TEXT}/versions/1.0.0") == {
        "version": "1.0.0",
        "status": "published",
        "prerelease": False,
        "risk": "L1",
        "published_at": "2026-01-01T08:00:00Z",
        "package_id": TEXT,
        "type": "function",
        "platform": ">=1.0,<2",
        "size": package.size,
        "sha256": package.sha256,
        "permissions": {
            "network": ["api.example.com"],
            "subprocess": False,
            "limits": {"timeout_seconds": 30, "memory_mb": 256},
            "actions": [{"name": "count_words", "side_effect": False}],
            "secrets": [],
            "runtime": [],
        },
        "permissions_sha256": package.permissions_sha256,
        "has_readme": True,
        "has_icon": False,
        "blocks": [],
        "changes": None,
    }


async def test_blocks_give_every_reason(scene: StoreScene, api: StoreApi) -> None:
    """过期时目录还能看，但不能安装；几个原因一起给出来。"""
    withdrawn = function_package("1.0.0")
    scene.repo.publish(withdrawn, function_package("1.1.0"))
    scene.repo.withdraw(withdrawn)
    await scene.sync()
    await scene.set_state(expires_at=utcnow() - timedelta(minutes=1))
    old = await _body(api, f"/packages/{TEXT}/versions/1.0.0")
    new = await _body(api, f"/packages/{TEXT}/versions/1.1.0")
    assert [item["code"] for item in old["blocks"]] == [
        "STORE_INDEX_STALE",
        "PACKAGE_NOT_INSTALLABLE",
    ]
    assert [item["code"] for item in new["blocks"]] == ["STORE_INDEX_STALE"]


@pytest.mark.parametrize("revoked", [False, True], ids=["installed", "revoked"])
async def test_changes_compare_with_the_installed_version(
    scene: StoreScene, api: StoreApi, revoked: bool
) -> None:
    """和装着的版本比，不和目录里的上一个版本比；装着的被吊销了也能比：正是要看升级到哪个版本。"""
    current = function_package("1.0.0")
    scene.repo.publish(current, function_package("1.1.0", **ONLINE))
    scene.repo.publish(function_package("1.2.0", **ONLINE))
    await scene.install(current)
    if revoked:
        scene.repo.revoke(current)
    await scene.sync()
    body = await _body(api, f"/packages/{TEXT}/versions/1.2.0")
    assert (body["changes"]["base_version"], body["changes"]["expanded"]) == ("1.0.0", True)
    assert [item["kind"] for item in body["changes"]["changes"]] != []
    assert body["blocks"] == []
