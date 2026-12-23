"""读检查进程、store-checker 交回来的报告（docs/design/store-v1.md 4.6）。"""

from __future__ import annotations

from pydantic import ValidationError

from app.checker.contracts import CheckReport

# 八项各最多 200 条、每条最多 1000 字，加上清单和权限摘要，正常的报告到不了这个大小
REPORT_MAX_BYTES = 8 * 1024 * 1024


class CheckFailedError(Exception):
    """这一次检查没有结论，要重试。说明里不带内部细节，细节在日志里。"""


class CheckTimeoutError(CheckFailedError):
    pass


def parse_report(raw: bytes) -> CheckReport:
    """格式不对、少了一项的都不收：缺的那一项说不定正好没跑，不能当作通过。"""
    try:
        report = CheckReport.model_validate_json(raw)
    except ValidationError:
        raise CheckFailedError("检查报告读不懂") from None
    if not report.is_complete():
        raise CheckFailedError("检查报告不完整")
    return report
