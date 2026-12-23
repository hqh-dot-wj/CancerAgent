"""取要装的那个版本：查能不能装、下载、解包、核对（docs/design/store-v1.md 7.2 第 2–5 步）。

安装和升级共用：
- 查完目录就放开事务，问 executor、下载、解包的几秒里不占数据库连接；
- 所以调用方写库之前要在锁里再查一遍（catalog_version 带 lock、ensure_unblocked、
  ensure_same_content）：这段时间里目录可能换过，这个版本可能刚被撤回、吊销；
- 清单、风险等级、权限摘要是平台按下载的制品自己算的，和目录、和管理员确认过的对不上就不装。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.core.utils import sha256_hex, utcnow
from app.toolhub.admin.context import AdminContext
from app.toolhub.admin.package_checks import index_stale, install_blocks, platform_mismatch
from app.toolhub.enums import InstallBlock
from app.toolhub.errors import executor_unavailable
from app.toolhub.package_errors import (
    install_blocked,
    package_invalid,
    package_manifest_mismatch,
    package_verification_failed,
    permissions_changed,
    store_not_enabled,
    store_unreachable,
)
from app.toolhub.packages.ports import (
    NoTrustedIndexError,
    RuntimeCatalogError,
    StoreClient,
    StoreUnreachableError,
    TargetInvalidError,
)
from app.toolhub.packages.requirements import unmet_requirements
from app.toolhub.packages.rules import InspectedPackage, PackageRejected, inspect_package
from app.toolhub.packages.rules.limits import PACKAGE_MAX_BYTES
from app.toolhub.store_tables import StorePackageVersionTable
from app.toolhub.tables import InstalledToolTable

__all__ = [
    "DownloadedPackage",
    "WantedVersion",
    "catalog_version",
    "download_package",
    "ensure_same_content",
    "ensure_unblocked",
    "request_deadline",
]

# 从收到请求算起，问 executor、下载、写对象存储合计最多这么久；到点时按正在等的那一方报错
REQUEST_SECONDS = 30.0


@dataclass(frozen=True, slots=True)
class WantedVersion:
    """permissions_sha256 是页面上确认过的那份权限的摘要值。"""

    package_id: str
    version: str
    permissions_sha256: str


@dataclass(frozen=True, slots=True)
class DownloadedPackage:
    data: bytes
    package: InspectedPackage


def request_deadline() -> float:
    """事件循环的时钟，给 asyncio.timeout_at 用。"""
    return asyncio.get_running_loop().time() + REQUEST_SECONDS


# ---------------------------------------------------------------- 目录


def _store_client(ctx: AdminContext) -> StoreClient:
    store = ctx.require_packages().store
    if store is None:
        raise store_not_enabled()
    return store


async def catalog_version(
    ctx: AdminContext, wanted: WantedVersion, *, lock: bool = False
) -> StorePackageVersionTable:
    """目录里的这个版本，什么状态都返回。没有时先看目录是不是过期：过期的目录里没有，不等于仓库里
    也没有。"""
    _store_client(ctx)
    store = ctx.stores.packages
    find = store.lock_store_version if lock else store.get_store_version
    row = await find(wanted.package_id, wanted.version)
    if row is not None:
        return row
    state = await store.get_sync_state()
    if index_stale(state.expires_at if state is not None else None, utcnow()):
        raise install_blocked(InstallBlock.STORE_INDEX_STALE)
    raise install_blocked(InstallBlock.PACKAGE_NOT_INSTALLABLE, "仓库目录里没有这个版本")


async def ensure_unblocked(
    ctx: AdminContext, row: StorePackageVersionTable, installed: InstalledToolTable | None
) -> None:
    """有几个原因时报第一个（package_checks.py 的顺序）。"""
    blocks = await install_blocks(ctx, row, installed)
    if blocks:
        raise install_blocked(blocks[0].code, blocks[0].message)


def ensure_same_content(row: StorePackageVersionTable, sha256: str) -> None:
    if row.sha256 != sha256:
        raise package_verification_failed("内容和仓库目录里登记的不一样")


# ---------------------------------------------------------------- 平台和运行环境


def _ensure_platform(specifier: str) -> None:
    mismatch = platform_mismatch(specifier)
    if mismatch is not None:
        raise install_blocked(InstallBlock.PACKAGE_INCOMPATIBLE, mismatch)


async def _ensure_runtime(ctx: AdminContext, runtime: Mapping[str, Any], deadline: float) -> None:
    try:
        async with asyncio.timeout_at(deadline):
            environments = await ctx.require_packages().runtimes.environments()
    except (RuntimeCatalogError, TimeoutError) as exc:
        raise executor_unavailable("取不到运行环境的清单，不能检查依赖的库") from exc
    unmet = unmet_requirements(runtime, environments)
    if unmet:
        raise install_blocked(InstallBlock.PACKAGE_RUNTIME_UNAVAILABLE, "；".join(unmet))


# ---------------------------------------------------------------- 下载和核对


async def _download(ctx: AdminContext, target_path: str, deadline: float) -> bytes:
    try:
        async with asyncio.timeout_at(deadline):
            return await _store_client(ctx).fetch_target(target_path, max_bytes=PACKAGE_MAX_BYTES)
    except (StoreUnreachableError, TimeoutError) as exc:
        raise store_unreachable() from exc
    except NoTrustedIndexError as exc:  # 查过目录以后刚好执行了 store reset-trust
        raise install_blocked(InstallBlock.STORE_INDEX_STALE) from exc
    except TargetInvalidError as exc:
        raise package_verification_failed(str(exc) or None) from exc


async def _inspect(data: bytes) -> InspectedPackage:
    """解包要算几十毫秒，放到线程里。"""
    try:
        return await asyncio.to_thread(inspect_package, data)
    except PackageRejected as exc:
        raise package_invalid(
            {"code": issue.code, "path": issue.path, "message": issue.message}
            for issue in exc.issues
        ) from exc


def _ensure_as_listed(
    package: InspectedPackage, row: StorePackageVersionTable, package_type: str
) -> None:
    """包里的和目录里登记的逐项比。页面给管理员确认的就是目录里的权限，它和包对不上时重新确认多少次
    都一样，所以在这里报，不报 PERMISSIONS_CHANGED。"""
    identity = package.identity
    listed = {
        "id": (identity.package_id, row.package_id),
        "version": (identity.version, row.version),
        "type": (identity.type, package_type),
        "风险等级": (package.facts.risk, row.risk),
    }
    for name, (found, expected) in listed.items():
        if found != expected:
            raise package_manifest_mismatch(f"{name}：包里是 {found}，目录里是 {expected}")
    if package.facts.permissions_sha256 != row.permissions_sha256:
        raise package_manifest_mismatch("权限：包里的和目录里登记的不一样")


async def download_package(
    ctx: AdminContext, wanted: WantedVersion, row: StorePackageVersionTable, *, deadline: float
) -> DownloadedPackage:
    """row 是查过能装的那一行。目录里只有 requires，先按它问一遍运行环境，不满足就不用下载了；
    清单拿到以后，平台和运行环境（连 base）都按清单再查一遍。"""
    listed = await ctx.stores.packages.get_store_package(wanted.package_id)
    if listed is None or row.target_path is None:
        raise install_blocked(InstallBlock.PACKAGE_NOT_INSTALLABLE, "仓库目录里没有这个版本")
    package_type = listed.type
    await ctx.stores.commit()  # 到这里只读过库，放开事务
    await _ensure_runtime(ctx, {"requires": row.runtime}, deadline)
    data = await _download(ctx, row.target_path, deadline)
    ensure_same_content(row, sha256_hex(data))
    package = await _inspect(data)
    _ensure_as_listed(package, row, package_type)
    if package.facts.permissions_sha256 != wanted.permissions_sha256:
        raise permissions_changed()
    manifest = package.facts.manifest
    _ensure_platform(manifest["platform"])
    await _ensure_runtime(ctx, manifest["runtime"], deadline)
    return DownloadedPackage(data, package)
