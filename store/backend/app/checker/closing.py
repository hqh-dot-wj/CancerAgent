"""给没有下文的检查一个结局（docs/design/store-v1.md 4.5、4.6）。

检查任务的最后一次会自己写结论。连这一步都没做成的（进程每次都在半路没了，写结论时数据库正好断了），
任务已经结束，版本却还停在检查中：发布者不能重新上传这个版本号，仓库人员也不能重新检查。这里把这样的
版本记成未通过，报告里写明没有跑完。只改库，不碰包的内容。

上传、重新检查时，版本和任务在同一个事务里写，所以检查中的版本一定有排着或者跑着的任务；没有的，就是
没有人管了。租约过期的还算跑着，worker 会重新取走。
"""

from __future__ import annotations

import logging

from sqlalchemy import ColumnElement, and_, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.checker.records import not_run_report, record_outcome, replace_reports
from app.enums import JobKind, JobStatus, VersionStatus
from app.jobs.tables import JobTable
from app.packages.access import VersionLabel
from app.packages.tables import PackageVersionTable

logger = logging.getLogger(__name__)

_ACTIVE = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)


def _is_abandoned() -> ColumnElement[bool]:
    """检查中，却没有活动的检查任务。"""
    active_job = exists().where(
        JobTable.kind == JobKind.CHECK_VERSION.value,
        JobTable.dedup_key == PackageVersionTable.id,
        JobTable.status.in_(_ACTIVE),
    )
    return and_(PackageVersionTable.status == VersionStatus.CHECKING.value, ~active_job)


async def close_abandoned_checks(session: AsyncSession) -> None:
    """别的 worker 正在收尾的跳过。

    先锁住，再按锁住以后的情形看一次才改：两步之间可能刚好有人重新检查过，又排上了任务。
    """
    table = PackageVersionTable
    found = await session.scalars(
        select(table.id).where(_is_abandoned()).with_for_update(skip_locked=True)
    )
    candidates = found.all()
    if not candidates:
        return
    closed = await session.execute(
        update(table)
        .where(table.id.in_(candidates), _is_abandoned())
        .values(status=VersionStatus.REJECTED.value)
        .returning(table.id, table.package_id, table.version)
    )
    labels = {row.id: VersionLabel(row.package_id, row.version) for row in closed}
    report = not_run_report()
    await replace_reports(session, list(labels), report)
    for label in labels.values():
        logger.warning("%s 的检查一直没有跑完，记成未通过", label)
        record_outcome(session, label, report, status=VersionStatus.REJECTED)
