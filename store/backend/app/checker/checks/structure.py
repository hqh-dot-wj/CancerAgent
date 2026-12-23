"""第一项，结构：按 3.1–3.5 检查压缩包、清单和 SKILL.md，规则在 app/packages/rules/。"""

from __future__ import annotations

from app.checker.contracts import Finding
from app.checker.findings import make_finding
from app.enums import FindingLevel
from app.packages.rules import InspectedPackage, Issue, PackageRejected, inspect_package

NAME = "structure"
VERSION = "1"


def _finding(issue: Issue) -> Finding:
    """清单里的位置是 manifest.json# 加 JSON Pointer，拆成文件和说明。"""
    file, _, pointer = issue.path.partition("#")
    message = f"{pointer}：{issue.message}" if pointer else issue.message
    return make_finding(issue.code, FindingLevel.ERROR, message, file=file)


def inspect(data: bytes) -> tuple[InspectedPackage | None, list[Finding]]:
    try:
        return inspect_package(data), []
    except PackageRejected as exc:
        return None, [_finding(issue) for issue in exc.issues]
