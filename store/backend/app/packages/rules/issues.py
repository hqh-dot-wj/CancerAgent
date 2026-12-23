"""包的问题（docs/api/agentpkg/README.md 的错误码表）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from .text import escaped, shortened

ISSUES_MAX = 100
MANIFEST_PATH = "manifest.json"
# 合规的路径最长 807 字节；更长的只会出现在「路径太长」这类问题里
_PATH_SHOWN_MAX = 1000
_MESSAGE_SHOWN_MAX = 500


class IssueCode(StrEnum):
    PACKAGE_ARCHIVE_INVALID = "PACKAGE_ARCHIVE_INVALID"
    PACKAGE_TOO_LARGE = "PACKAGE_TOO_LARGE"
    PACKAGE_PATH_INVALID = "PACKAGE_PATH_INVALID"
    PACKAGE_PATH_DUPLICATE = "PACKAGE_PATH_DUPLICATE"
    PACKAGE_ENTRY_TYPE_NOT_ALLOWED = "PACKAGE_ENTRY_TYPE_NOT_ALLOWED"
    PACKAGE_FILE_TYPE_NOT_ALLOWED = "PACKAGE_FILE_TYPE_NOT_ALLOWED"
    PACKAGE_TEXT_NOT_UTF8 = "PACKAGE_TEXT_NOT_UTF8"
    PACKAGE_UNEXPECTED_FILE = "PACKAGE_UNEXPECTED_FILE"
    PACKAGE_FILE_MISSING = "PACKAGE_FILE_MISSING"
    PACKAGE_ICON_INVALID = "PACKAGE_ICON_INVALID"
    MANIFEST_INVALID = "MANIFEST_INVALID"
    SKILL_INVALID = "SKILL_INVALID"


@dataclass(frozen=True, slots=True)
class Issue:
    """path 是包内路径；清单里的位置是 manifest.json# 加 JSON Pointer；整个包的问题为空字符串。"""

    code: IssueCode
    path: str
    message: str


class PackageRejected(Exception):
    """包不合规。issues 至少一条，最多 ISSUES_MAX 条。"""

    def __init__(self, issues: Sequence[Issue]) -> None:
        super().__init__(f"包不合规：{len(issues)} 处问题")
        self.issues = tuple(issues[:ISSUES_MAX])


class IssueLog:
    """攒起来一起报的问题。完全相同的只记一次，满 ISSUES_MAX 就不再记。

    路径和键名来自不可信的包，先截断、去重，再转义：重复的不用每次都逐字转义。
    """

    def __init__(self) -> None:
        self._issues: dict[Issue, Issue] = {}

    def __bool__(self) -> bool:
        return bool(self._issues)

    @property
    def full(self) -> bool:
        return len(self._issues) >= ISSUES_MAX

    def add(self, code: IssueCode, path: str, message: str) -> None:
        found = Issue(
            code, shortened(path, _PATH_SHOWN_MAX), shortened(message, _MESSAGE_SHOWN_MAX)
        )
        if not self.full and found not in self._issues:
            self._issues[found] = Issue(
                code,
                shortened(escaped(found.path), _PATH_SHOWN_MAX),
                shortened(escaped(found.message), _MESSAGE_SHOWN_MAX),
            )

    def add_manifest(self, pointer: str, message: str) -> None:
        """清单里的问题，pointer 是 JSON Pointer，根为空串。"""
        self.add(IssueCode.MANIFEST_INVALID, f"{MANIFEST_PATH}#{pointer}", message)

    def extend(self, issues: Sequence[Issue]) -> None:
        for issue in issues:
            self.add(issue.code, issue.path, issue.message)

    def items(self) -> tuple[Issue, ...]:
        return tuple(self._issues.values())


def rejected(code: IssueCode, path: str, message: str) -> PackageRejected:
    """只有一处问题的拒绝。"""
    log = IssueLog()
    log.add(code, path, message)
    return PackageRejected(log.items())
