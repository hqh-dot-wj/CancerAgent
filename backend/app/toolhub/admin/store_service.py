"""仓库目录和同步状态（docs/design/store-v1.md 6.4、7.7）。

- 目录只列有正式版的包；只有预发布版的，知道包 ID 时仍能打开详情；
- 吊销的版本一律当作没有。撤回的能看，不能新装（blocks 里说明原因）；
- README、图标由平台下载、按签名索引校验过才返回，浏览器不直接连仓库。执行了 store reset-trust、
  还没重新同步时没有签名索引可以核对，和目录过期报同一个错误。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

from app.core.locking import DistributedLockManager
from app.core.pagination import CursorPage
from app.core.utils import sha256_hex, utcnow
from app.toolhub.admin.context import AdminContext, toolhub_uninitialized
from app.toolhub.admin.package_checks import install_blocks
from app.toolhub.admin.package_permissions import permission_diff
from app.toolhub.admin.store_views import package_item, package_out, status_out, version_out
from app.toolhub.enums import InstallBlock, RiskLevel, StoreVersionStatus, ToolType
from app.toolhub.package_errors import (
    install_blocked,
    package_file_not_found,
    package_verification_failed,
    store_not_enabled,
    store_package_not_found,
    store_sync_unavailable,
    store_unreachable,
    store_version_not_found,
)
from app.toolhub.packages.ports import (
    NoTrustedIndexError,
    StoreUnreachableError,
    TargetInvalidError,
)
from app.toolhub.packages.rules.limits import ICON_MAX_BYTES, README_MAX_BYTES
from app.toolhub.repo.packages import get_current_version, installed_packages
from app.toolhub.repo.store import (
    get_store_package,
    get_store_version,
    get_sync_state,
    list_store_versions,
)
from app.toolhub.repo.store_catalog import CatalogFilters, list_catalog, list_revoked_installs
from app.toolhub.schemas.package_permissions import PermissionDiffOut
from app.toolhub.schemas.store import (
    StorePackageItem,
    StorePackageOut,
    StoreReadmeOut,
    StoreStatusOut,
    StoreVersionOut,
)
from app.toolhub.store_client.sync import SYNC_LOCK
from app.toolhub.store_tables import StorePackageVersionTable
from app.toolhub.tables import InstalledToolTable

SYNC_TASK = "app.toolhub.tasks.sync_store"
RECENT_REVOCATION_DAYS = 30
RECENT_REVOCATIONS_MAX = 5
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class SyncQueue(Protocol):
    """按任务名投递（CeleryTaskQueue）：失败时自己记日志、返回 False。"""

    async def send(self, name: str, *, kwargs: Mapping[str, bool]) -> bool: ...


@dataclass(frozen=True, slots=True)
class StoreFilters:
    """q 按显示名和包 ID 包含匹配。"""

    q: str | None = None
    package_type: ToolType | None = None
    risk: RiskLevel | None = None


@dataclass(frozen=True, slots=True)
class StoreIcon:
    """sha256 当 ETag 用：图标的内容不会变，浏览器可以一直缓存。"""

    content: bytes
    sha256: str


# ---------------------------------------------------------------- 同步状态


async def _is_syncing(ctx: AdminContext) -> bool:
    redis = getattr(ctx.request.app.state, "redis", None)
    locks = getattr(redis, "locks", None)
    return isinstance(locks, DistributedLockManager) and await locks.is_held(SYNC_LOCK)


async def _status(ctx: AdminContext, *, syncing: bool) -> StoreStatusOut:
    now = utcnow()
    since = now - timedelta(days=RECENT_REVOCATION_DAYS)
    return status_out(
        await get_sync_state(ctx.session),
        await list_revoked_installs(ctx.session, since=since, limit=RECENT_REVOCATIONS_MAX),
        syncing=syncing,
        web_url=ctx.settings.toolhub_store_web_url,
        now=now,
    )


async def get_status(ctx: AdminContext) -> StoreStatusOut:
    return await _status(ctx, syncing=await _is_syncing(ctx))


async def request_sync(ctx: AdminContext) -> StoreStatusOut:
    """投递后就算正在同步，页面接着轮询 status；任务拿不到锁时自己返回。"""
    queue: SyncQueue | None = getattr(ctx.request.app.state, "task_queue", None)
    if queue is None:
        raise toolhub_uninitialized("任务队列未就绪")
    if not await _is_syncing(ctx) and not await queue.send(SYNC_TASK, kwargs={"force": True}):
        raise store_sync_unavailable()
    return await _status(ctx, syncing=True)


# ---------------------------------------------------------------- 目录


async def list_packages(
    ctx: AdminContext, filters: StoreFilters, *, cursor: str | None, limit: int
) -> CursorPage[StorePackageItem]:
    wanted = CatalogFilters(filters.q, filters.package_type, filters.risk)
    page = await list_catalog(ctx.session, wanted, cursor=cursor, limit=limit)
    tools = await installed_packages(ctx.session, [row.package.id for row in page.rows])
    return CursorPage(
        items=[
            package_item(row.package, row.latest, tools.get(row.package.id)) for row in page.rows
        ],
        next_cursor=page.next_cursor,
        has_more=page.has_more,
        total=page.total,
        total_capped=page.total_capped,
    )


async def _installed_tool(ctx: AdminContext, package_id: str) -> InstalledToolTable | None:
    return (await installed_packages(ctx.session, [package_id])).get(package_id)


async def get_package(ctx: AdminContext, package_id: str) -> StorePackageOut:
    package = await get_store_package(ctx.session, package_id)
    if package is None:
        raise store_package_not_found()
    return package_out(
        package,
        await list_store_versions(ctx.session, package_id),
        await _installed_tool(ctx, package_id),
        web_url=ctx.settings.toolhub_store_web_url,
    )


async def _require_version(
    ctx: AdminContext, package_id: str, version: str
) -> StorePackageVersionTable:
    row = await get_store_version(ctx.session, package_id, version)
    if row is None or row.status == StoreVersionStatus.REVOKED:
        raise store_version_not_found()
    return row


async def _permission_changes(
    ctx: AdminContext, row: StorePackageVersionTable, tool: InstalledToolTable | None
) -> PermissionDiffOut | None:
    """和当前安装的版本比；没装过时为空。"""
    current = await get_current_version(ctx.session, tool) if tool is not None else None
    if current is None:
        return None
    return permission_diff(current.version, current.permissions, row.permissions or {})


async def get_version(ctx: AdminContext, package_id: str, version: str) -> StoreVersionOut:
    row = await _require_version(ctx, package_id, version)
    package = await get_store_package(ctx.session, package_id)
    if package is None:
        raise store_version_not_found()
    tool = await _installed_tool(ctx, package_id)
    return version_out(
        package,
        row,
        blocks=await install_blocks(ctx, row, tool),
        changes=await _permission_changes(ctx, row, tool),
    )


# ---------------------------------------------------------------- README、图标


async def _download(ctx: AdminContext, path: str | None, max_bytes: int) -> bytes:
    if path is None:
        raise package_file_not_found()
    store = ctx.require_packages().store
    if store is None:
        raise store_not_enabled()
    # 先还数据库连接：列表页同时取几十个图标，仓库慢的时候不能都占着连接等
    await ctx.stores.commit()
    try:
        return await store.fetch_target(path, max_bytes=max_bytes)
    except StoreUnreachableError as exc:
        raise store_unreachable() from exc
    except NoTrustedIndexError as exc:
        raise install_blocked(InstallBlock.STORE_INDEX_STALE) from exc
    except TargetInvalidError as exc:
        raise package_verification_failed(str(exc)) from exc


async def get_readme(ctx: AdminContext, package_id: str, version: str) -> StoreReadmeOut:
    row = await _require_version(ctx, package_id, version)
    data = await _download(ctx, row.readme_path, README_MAX_BYTES)
    try:
        return StoreReadmeOut(text=data.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise package_verification_failed("README 不是 UTF-8 文本") from exc


async def get_icon(ctx: AdminContext, package_id: str, version: str) -> StoreIcon:
    row = await _require_version(ctx, package_id, version)
    data = await _download(ctx, row.icon_path, ICON_MAX_BYTES)
    if not data.startswith(_PNG_SIGNATURE):
        raise package_verification_failed("图标不是 PNG 图片")
    return StoreIcon(content=data, sha256=sha256_hex(data))
