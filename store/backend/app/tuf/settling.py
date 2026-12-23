"""timestamp.json 传上去以后的收尾，在一个事务里（docs/design/store-v1.md 5.4 第 5 步）。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from app.audit import SYSTEM_ACTOR, AuditEvent, record
from app.enums import VersionStatus
from app.tuf.issuing import Issued, mark_published
from app.tuf.releases import Release, settle_releases
from app.tuf.state import MetadataLock, SigningContext


def _summary(issued: Sequence[Issued], releases: Sequence[Release]) -> dict[str, object]:
    changed = [release for release in releases if release.is_changed]
    by_target = {
        status.value: [release.label for release in changed if release.target is status]
        for status in (VersionStatus.PUBLISHED, VersionStatus.WITHDRAWN, VersionStatus.REVOKED)
    }
    versions = {item.role.value: item.version for item in issued}
    return versions | {status: labels for status, labels in by_target.items() if labels}


async def settle(
    ctx: SigningContext,
    lock: MetadataLock,
    issued: Sequence[Issued],
    releases: Sequence[Release],
    *,
    at: datetime,
    recovered: bool = False,
) -> None:
    """记成上线，改版本的状态，记审计。

    at 是这一套签出来的时间，也写在公开的目录、吊销清单里。recovered 表示这是替上一次补做的。
    锁中途丢了的话，别的进程可能已经接着做了：抛异常，什么都不改，留给下一次。
    """
    await lock.ensure_held()
    summary = _summary(issued, releases) | ({"recovered": True} if recovered else {})
    async with ctx.session_factory() as session, session.begin():
        await mark_published(session, issued, at)
        await settle_releases(session, releases, at)
        record(session, AuditEvent("signing.publish", SYSTEM_ACTOR, ("tuf", None), summary))
