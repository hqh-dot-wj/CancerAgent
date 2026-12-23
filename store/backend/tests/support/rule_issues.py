"""包规则的断言辅助：查一遍，返回问题的错误码和位置。"""

from __future__ import annotations

from app.packages import rules

type Found = list[tuple[str, str]]


def package_issues(data: bytes) -> Found:
    """整个包的问题，按报出来的顺序；合规时为空。"""
    try:
        rules.inspect_package(data)
    except rules.PackageRejected as exc:
        return shown(exc.issues)
    return []


def shown(issues: tuple[rules.Issue, ...]) -> Found:
    return [(issue.code.value, issue.path) for issue in issues]
