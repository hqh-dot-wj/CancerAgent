"""检查器的接口（docs/design/store-v1.md 4.6）。

结构通过以后，其余七项拿到同一个 CheckContext，各自返回查到的问题，结论由 findings.conclude 定。
检查器自己出了问题就抛 CheckerError（或者别的异常），由 pipeline 记成 error。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from app.checker.contracts import Finding
from app.checker.settings import CheckerSettings
from app.packages.rules import InspectedPackage

PACKAGE_DIRECTORY = "package"
PYTHON_SUFFIX = ".py"


@dataclass(frozen=True, slots=True)
class CheckContext:
    """files 是包内路径 → 内容。scratch 是这次检查自己的临时目录，解开的包在 root 下。"""

    package: InspectedPackage
    files: Mapping[str, bytes]
    scratch: Path
    settings: CheckerSettings

    @property
    def root(self) -> Path:
        return self.scratch / PACKAGE_DIRECTORY

    @property
    def skill_directory(self) -> str | None:
        """技能目录的包内路径，函数包没有。"""
        skill = self.package.skill
        return None if skill is None else f"skills/{skill.name}"

    def text(self, path: str) -> str:
        """rules 已经确认是 UTF-8；开头的 BOM 不算内容。"""
        return self.files[path].decode("utf-8-sig")

    def python_files(self) -> Iterator[tuple[str, bytes]]:
        files = self.files.items()
        return ((path, data) for path, data in files if path.lower().endswith(PYTHON_SUFFIX))


@dataclass(frozen=True, slots=True)
class Checker:
    """tool 是用到的外部扫描器，开发环境里可以按它的名字跳过（STORE_CHECKER_SKIP）。"""

    name: str
    version: str
    check: Callable[[CheckContext], Awaitable[list[Finding]]]
    tool: str | None = None
