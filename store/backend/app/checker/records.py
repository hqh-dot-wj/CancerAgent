"""检查的结论写进库：报告和审计（docs/design/store-v1.md 4.5、4.6）。

检查任务、定时收尾（closing.py）和重新检查共用。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.checker.contracts import CHECKERS, CheckerResult, CheckReport, Finding
from app.enums import CheckResult, FindingLevel, ReviewReason, VersionStatus
from app.ids import utcnow
from app.packages.access import VersionLabel
from app.packages.tables import CheckReportTable

ACTION = "version.check"
STRUCTURE = CHECKERS[0]
NOT_RUN = "检查没有跑完，仓库人员可以重新检查"


def structure_report(result: CheckResult, rule: str, message: str) -> CheckReport:
    """只有结构一项的报告：没有跑成，或者对不上。"""
    now = utcnow()
    finding = Finding(rule=rule, level=FindingLevel.ERROR, message=message)
    entry = CheckerResult(
        checker=STRUCTURE,
        checker_version="-",
        result=result,
        findings=[finding],
        started_at=now,
        finished_at=now,
    )
    return CheckReport(results=[entry], inspected=None)


def not_run_report(message: str = NOT_RUN) -> CheckReport:
    return structure_report(CheckResult.ERROR, "check-error", message)


def names_with(report: CheckReport, result: CheckResult) -> list[str]:
    return [item.checker for item in report.results if item.result is result]


async def delete_reports(session: AsyncSession, version_ids: Sequence[str]) -> None:
    await session.execute(
        delete(CheckReportTable).where(CheckReportTable.version_id.in_(version_ids))
    )


def _columns(report: CheckReport) -> list[dict[str, Any]]:
    """每个检查器一行，除了版本 ID 以外的列。"""
    return [
        {
            "position": position,
            "checker": item.checker,
            "checker_version": item.checker_version,
            "result": item.result.value,
            "findings": [finding.model_dump(mode="json") for finding in item.findings],
            "started_at": item.started_at,
            "finished_at": item.finished_at,
        }
        for position, item in enumerate(report.results)
    ]


async def replace_reports(
    session: AsyncSession, version_ids: Sequence[str], report: CheckReport
) -> None:
    """这几个版本上次的报告整个换掉，换成同一份。"""
    await delete_reports(session, version_ids)
    rows = _columns(report)
    session.add_all(
        CheckReportTable(version_id=version_id, **row) for version_id in version_ids for row in rows
    )


def record_outcome(
    session: AsyncSession,
    label: VersionLabel,
    report: CheckReport,
    *,
    status: VersionStatus,
    reasons: Sequence[ReviewReason] = (),
) -> None:
    summary = {
        "status": status.value,
        "review_reasons": [reason.value for reason in reasons],
        **{kind.value: names_with(report, kind) for kind in CheckResult},
    }
    target = ("version", str(label))
    audit.record(session, audit.AuditEvent(ACTION, audit.SYSTEM_ACTOR, target, summary))
