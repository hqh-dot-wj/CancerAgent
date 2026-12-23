"""装包、升级时制品的写入和清理（docs/design/store-v1.md 7.1–7.3、7.5）。

每装一次写一个新的对象（packages/archives.py 的 archive_object_key）；升级到还保留着的版本时，写回
原来那一行的键。写制品、加版本行的都先取这个包的锁（repo/packages.py）；删制品的也先取锁，再确认没有
版本引用它：提交时断了连接，数据库可能还在提交，等到锁才知道版本行写没写成。

删不掉只记日志，不影响已经做完的事：没有版本引用的制品不会被执行，只是一直占着地方（一个最多
8 MiB）。日志里有对象键，确认没有版本引用它以后可以手工删。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from sqlalchemy.exc import SQLAlchemyError

from app.toolhub.admin.context import AdminContext
from app.toolhub.package_errors import package_archive_not_saved, package_archive_unavailable
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.packages.ports import ArchiveUnavailableError

__all__ = ["discard_archives", "read_archive", "saved_archive"]

logger = logging.getLogger(__name__)

CLEANUP_SECONDS = 10.0


async def read_archive(ctx: AdminContext, row: ToolPackageVersionTable) -> bytes:
    """读出来的内容已经核对过 sha256。先放开事务，存储慢的时候不占着数据库连接：调用方到这里只能
    读过库。"""
    await ctx.stores.commit()
    try:
        return await ctx.require_packages().archives.read(row.object_key, row.sha256)
    except ArchiveUnavailableError as exc:
        raise package_archive_unavailable() from exc


async def _delete_unused(ctx: AdminContext, package_id: str, object_keys: Sequence[str]) -> None:
    await ctx.stores.rollback()  # 失败的事务先结束；提交过的，这一步什么也不做
    if ctx.packages is None:
        raise ArchiveUnavailableError("包的存储没有装配")
    await ctx.stores.packages.lock_package(package_id)
    unused = await ctx.stores.packages.list_unused_archives(object_keys)
    await ctx.packages.archives.delete(unused)
    await ctx.stores.commit()  # 只为放开锁


async def discard_archives(ctx: AdminContext, package_id: str, object_keys: Sequence[str]) -> None:
    """删掉其中没有版本引用的。要在提交或者失败以后调：手上没提交的修改会丢。"""
    if not object_keys:
        return
    try:
        async with asyncio.timeout(CLEANUP_SECONDS):
            await _delete_unused(ctx, package_id, object_keys)
    except (ArchiveUnavailableError, SQLAlchemyError, TimeoutError):
        keys = ", ".join(object_keys)
        logger.warning("toolhub.package.archive_cleanup_failed: %s", keys, exc_info=True)
        await ctx.stores.rollback()


@asynccontextmanager
async def saved_archive(
    ctx: AdminContext, row: ToolPackageVersionTable, data: bytes, *, deadline: float
) -> AsyncIterator[None]:
    """写好制品，执行里面的写库，再提交。哪一步失败都撤掉事务、删掉制品，抛出原来的错误。

    调用方要先取到这个包的锁。deadline 是事件循环的时钟。
    """
    done = False
    try:
        try:
            async with asyncio.timeout_at(deadline):
                await ctx.require_packages().archives.save(row.object_key, data)
        except (ArchiveUnavailableError, TimeoutError) as exc:
            raise package_archive_not_saved() from exc
        yield
        await ctx.stores.commit()
        done = True
    finally:
        if not done:
            await discard_archives(ctx, row.package_id, [row.object_key])
