"""check_version 任务：跑自动检查，写报告，决定下一个状态（docs/design/store-v1.md 4.5、4.6）。

- 有一项不通过就是 rejected；都通过了，按审核策略进 in_review 或者 signing。
- 检查器出错、超时，或者整次检查没跑成：抛异常让任务重试；最后一次记成 rejected，报告里有 error。
  最后一次也没来得及写的，由定时任务收尾（closing.py）。
- 结果在一个事务里写完。写之前锁住版本再看一次状态，不在检查中的（被吊销整个包时驳回了，或者另一个
  worker 已经写过了）什么都不动，所以重复执行结果一样。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.checker.contracts import CheckReport, InspectedOut
from app.checker.policy import ReviewFacts, review_reasons
from app.checker.records import (
    NOT_RUN,
    names_with,
    not_run_report,
    record_outcome,
    replace_reports,
    structure_report,
)
from app.config import StoreSettings
from app.enums import ActiveStatus, CheckResult, ReviewDecision, ReviewReason, VersionStatus
from app.jobs.context import JobContext, JobRun
from app.jobs.queue import enqueue_publish
from app.packages.access import VersionLabel, find_base_version
from app.packages.rules import is_expanded, permission_changes
from app.packages.tables import PackageTable, PackageVersionTable
from app.publishers.tables import PublisherTable
from app.review.tables import ReviewTable
from app.storage import Bucket, ObjectMissingError

logger = logging.getLogger(__name__)


class ArtifactError(Exception):
    """私有桶里的制品有问题。"""


class CheckIncompleteError(Exception):
    """有检查器出错，又没有别的检查不通过：还说不上结论，要重试。"""


@dataclass(frozen=True, slots=True)
class _Subject:
    """要检查的版本，这几样上传以后就不变了。"""

    version_id: str
    label: VersionLabel
    package_type: str
    object_key: str
    sha256: str


async def _find_subject(ctx: JobContext, version_id: str) -> _Subject | None:
    """版本不在检查中时为空。"""
    stmt = (
        select(PackageVersionTable, PackageTable.type)
        .join(PackageTable, PackageTable.id == PackageVersionTable.package_id)
        .where(
            PackageVersionTable.id == version_id,
            PackageVersionTable.status == VersionStatus.CHECKING.value,
        )
    )
    async with ctx.session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    version, package_type = row
    label = VersionLabel(version.package_id, version.version)
    return _Subject(version.id, label, package_type, version.object_key, version.sha256)


def _is_same_package(manifest: dict[str, Any], subject: _Subject) -> bool:
    found = (manifest.get("id"), manifest.get("version"), manifest.get("type"))
    return found == (subject.label.package_id, subject.label.version, subject.package_type)


async def _check(ctx: JobContext, subject: _Subject) -> CheckReport:
    try:
        package = await ctx.storage.get(Bucket.PRIVATE, subject.object_key)
    except ObjectMissingError:
        raise ArtifactError("私有桶里找不到制品") from None
    if hashlib.sha256(package).hexdigest() != subject.sha256:
        raise ArtifactError("制品的内容和上传时的不一致")
    report = await ctx.checker.run(package)
    if report.inspected is not None and not _is_same_package(report.inspected.manifest, subject):
        message = "清单里的 id、version、type 和上传时读出来的不同"
        return structure_report(CheckResult.FAILED, "PACKAGE_IDENTITY_MISMATCH", message)
    return report


async def _write_inspected(
    session: AsyncSession,
    package: PackageTable,
    version: PackageVersionTable,
    inspected: InspectedOut,
) -> None:
    version.manifest = inspected.manifest
    version.risk = inspected.risk
    version.permissions = inspected.permissions
    version.permissions_sha256 = inspected.permissions_sha256
    # 包的显示名和简介取最近一次上传的：重新检查旧版本时不换
    newer = select(PackageVersionTable.id).where(
        PackageVersionTable.package_id == package.id, PackageVersionTable.id > version.id
    )
    if await session.scalar(newer.limit(1)) is None:
        package.display_name = inspected.manifest["displayName"]
        package.summary = inspected.manifest["summary"]


async def _was_rejected(session: AsyncSession, label: VersionLabel) -> bool:
    """仓库人员驳回过这个版本号。自动检查通过了，也不能推翻人的结论；重新上传的也一样。"""
    stmt = (
        select(ReviewTable.id)
        .join(PackageVersionTable, PackageVersionTable.id == ReviewTable.version_id)
        .where(
            PackageVersionTable.package_id == label.package_id,
            PackageVersionTable.version == label.version,
            ReviewTable.decision == ReviewDecision.REJECT.value,
        )
    )
    return await session.scalar(stmt.limit(1)) is not None


async def _reasons(
    session: AsyncSession,
    subject: _Subject,
    report: CheckReport,
    inspected: InspectedOut,
    *,
    publisher_id: str,
    settings: StoreSettings,
) -> list[ReviewReason]:
    publisher = await session.get_one(PublisherTable, publisher_id)
    base = await find_base_version(session, subject.label)
    changes = (
        permission_changes(base.permissions, inspected.permissions)
        if base is not None and base.permissions is not None
        else ()
    )
    facts = ReviewFacts(
        version_id=subject.version_id,
        risk=inspected.risk,
        network=inspected.permissions["network"],
        new_publisher=publisher.first_approved_at is None,
        publisher_disabled=publisher.status != ActiveStatus.ACTIVE.value,
        previously_rejected=await _was_rejected(session, subject.label),
        permissions_expanded=is_expanded(changes),
        has_warnings=bool(names_with(report, CheckResult.WARNING)),
    )
    return review_reasons(
        facts, policy=settings.review_policy, l1_sample_percent=settings.review_l1_sample_percent
    )


def _next_status(report: CheckReport, reasons: list[ReviewReason]) -> VersionStatus:
    if not report.passed():
        return VersionStatus.REJECTED
    return VersionStatus.IN_REVIEW if reasons else VersionStatus.SIGNING


async def _finish(ctx: JobContext, subject: _Subject, report: CheckReport) -> None:
    async with ctx.session_factory() as session, session.begin():
        # 锁的顺序是先包后版本，见 app/packages/access.py
        package = await session.get_one(
            PackageTable, subject.label.package_id, with_for_update=True
        )
        version = await session.get_one(
            PackageVersionTable, subject.version_id, with_for_update=True
        )
        if version.status != VersionStatus.CHECKING.value:
            return
        await replace_reports(session, [version.id], report)
        reasons: list[ReviewReason] = []
        if report.inspected is not None:
            await _write_inspected(session, package, version, report.inspected)
            if report.passed():
                reasons = await _reasons(
                    session,
                    subject,
                    report,
                    report.inspected,
                    publisher_id=package.publisher_id,
                    settings=ctx.settings,
                )
        status = _next_status(report, reasons)
        version.review_reasons = [reason.value for reason in reasons]
        version.status = status.value
        if status is VersionStatus.SIGNING:
            await enqueue_publish(session)
        record_outcome(session, subject.label, report, status=status, reasons=reasons)


async def handle_check_version(ctx: JobContext, run: JobRun) -> None:
    version_id = str(run.payload["version_id"])
    subject = await _find_subject(ctx, version_id)
    if subject is None:
        logger.info("版本 %s 不在检查中，跳过", version_id)
        return
    try:
        report = await _check(ctx, subject)
        broken = names_with(report, CheckResult.ERROR)
        if broken and not run.is_last and not names_with(report, CheckResult.FAILED):
            raise CheckIncompleteError(f"检查器出错：{'、'.join(broken)}")
        await _finish(ctx, subject, report)
    except Exception as exc:
        if not run.is_last:
            raise
        logger.exception("版本 %s 的检查最后一次也没有跑成", version_id)
        message = f"{exc}，{NOT_RUN}" if isinstance(exc, ArtifactError) else NOT_RUN
        await _finish(ctx, subject, not_run_report(message))
