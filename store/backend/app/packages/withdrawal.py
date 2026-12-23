"""撤回与恢复（docs/design/store-v1.md 4.5 第 5 步、4.8）。

发布者和仓库人员都能做。这里只写 pending_status 并投递任务，等新的元数据发布出去，任务再改 status。
"""

from __future__ import annotations

from app.enums import VersionStatus
from app.errors import StoreError, conflict
from app.jobs.queue import enqueue_publish
from app.packages.access import VersionLabel, find_version
from app.packages.schemas import VersionBrief
from app.packages.tables import PackageVersionTable
from app.packages.views import load_brief
from app.packages.writes import WriteContext
from app.publishers.access import require_active_publisher


def status_invalid(title: str) -> StoreError:
    return conflict("VERSION_STATUS_INVALID", title)


async def _lock_settled(ctx: WriteContext, label: VersionLabel) -> PackageVersionTable:
    """锁住版本；它没有等着发布的变动，而且这个人现在能改它。"""
    entry = await find_version(ctx.session, ctx.account, label, lock=True)
    if not ctx.account.is_staff:
        require_active_publisher(ctx.account)
    if entry.version.pending_status is not None:
        raise conflict("VERSION_BUSY", "上一项变动还没发布出去，稍后再试")
    return entry.version


async def withdraw_version(ctx: WriteContext, label: VersionLabel) -> VersionBrief:
    async with ctx.audited("version.withdraw", ("version", str(label))):
        version = await _lock_settled(ctx, label)
        if version.status != VersionStatus.PUBLISHED.value:
            raise status_invalid("已发布的版本才能撤回")
        version.pending_status = VersionStatus.WITHDRAWN.value
        version.withdrawn_by = ctx.account.id
        await enqueue_publish(ctx.session)
    return await load_brief(ctx.session, version)


async def restore_version(ctx: WriteContext, label: VersionLabel) -> VersionBrief:
    async with ctx.audited("version.restore", ("version", str(label))):
        version = await _lock_settled(ctx, label)
        if version.status != VersionStatus.WITHDRAWN.value:
            raise status_invalid("已撤回的版本才能恢复")
        version.pending_status = VersionStatus.PUBLISHED.value
        await enqueue_publish(ctx.session)
    return await load_brief(ctx.session, version)
