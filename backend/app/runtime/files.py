"""运行产出的文件 run_file（docs/design/store-v1.md 10.5）。

能不能看由接口先按运行查（api/context.py 的 visible_run）；这里只认属于这次运行、或它调起的子运行的
文件：父运行的步骤里会出现子运行产出的文件。
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.storage import filename_or_unnamed
from app.core.utils import utcnow
from app.runtime.errors import run_file_expired, run_file_not_found
from app.runtime.schemas import RunFileLinkOut
from app.runtime.tables import RunFileTable, RunTable

if TYPE_CHECKING:
    from app.runtime.api.context import FileLinks

__all__ = ["DOWNLOAD_URL_TTL_SECONDS", "download_link", "get_run_file"]

DOWNLOAD_URL_TTL_SECONDS = 300  # 拿到就用：五分钟足够浏览器开始下载


async def get_run_file(
    session: AsyncSession, run_id: uuid.UUID, file_id: str
) -> RunFileTable | None:
    """属于这次运行，或者它往下调起的子运行的；调用链最多 2 层，往上找两级就够。"""
    own, parent = aliased(RunTable), aliased(RunTable)
    stmt = (
        select(RunFileTable)
        .outerjoin(own, own.id == RunFileTable.run_id)
        .outerjoin(parent, parent.id == own.parent_run_id)
        .where(
            RunFileTable.id == file_id,
            or_(
                RunFileTable.run_id == run_id,
                own.parent_run_id == run_id,
                parent.parent_run_id == run_id,
            ),
        )
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def download_link(
    session: AsyncSession, run_id: uuid.UUID, file_id: str, *, links: FileLinks
) -> RunFileLinkOut:
    row = await get_run_file(session, run_id, file_id)
    if row is None:
        raise run_file_not_found()
    now = utcnow()
    if row.purged_at is not None or row.expires_at <= now:
        raise run_file_expired()
    ttl, filename = DOWNLOAD_URL_TTL_SECONDS, filename_or_unnamed(row.name)
    url = links.presign_get_url(row.object_key, expires_in=ttl, filename=filename)
    return RunFileLinkOut(url=url, expires_at=now + timedelta(seconds=ttl), filename=filename)
