"""检查通过的包读出来的内容。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PackageIdentity:
    """清单里的 id、version、type、displayName、summary，只做了各自的格式检查。"""

    package_id: str
    version: str
    type: str
    display_name: str
    summary: str

    @property
    def namespace(self) -> str:
        return self.package_id.partition("/")[0]

    @property
    def name(self) -> str:
        return self.package_id.partition("/")[2]


@dataclass(frozen=True, slots=True)
class PackageFile:
    """包里的一个文件。is_text 按扩展名判断，内容已经确认是 UTF-8。"""

    path: str
    size: int
    is_text: bool


@dataclass(frozen=True, slots=True)
class SkillDocument:
    """SKILL.md：frontmatter 的六个键和正文。"""

    name: str
    description: str
    body: str
    license: str | None
    compatibility: str | None
    metadata: Mapping[str, str]
    allowed_tools: str | None
