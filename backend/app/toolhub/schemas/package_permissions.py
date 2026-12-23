"""包的权限摘要和两个版本之间的变化（docs/design/store-v1.md 3.6），仓库和已安装的包共用。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.core.schemas import BaseSchema

# 取值和顺序见 docs/api/agentpkg/README.md；secret 是要填的密钥配置项
PermissionChangeKind = Literal[
    "risk", "network", "subprocess", "timeout", "memory", "action", "secret", "runtime"
]
PermissionChangeType = Literal["added", "removed", "changed"]


class PermissionLimitsOut(BaseSchema):
    timeout_seconds: int
    memory_mb: int


class PermissionActionOut(BaseSchema):
    """函数包的操作，或者技能包的脚本。"""

    name: str
    side_effect: bool


class PermissionSummaryOut(BaseSchema):
    """安装、升级前要确认的内容；类型和风险等级在外层。"""

    network: list[str] = Field(description="能访问的域名")
    subprocess: bool
    limits: PermissionLimitsOut
    actions: list[PermissionActionOut]
    secrets: list[str] = Field(description="要填的密钥配置项")
    runtime: list[str] = Field(description="用到的预装库")


class PermissionChangeOut(BaseSchema):
    """name 是域名、操作、配置项或依赖的名字；before、after 只有等级、布尔、数字的变化才有。"""

    kind: PermissionChangeKind
    change: PermissionChangeType
    name: str | None
    before: bool | int | str | None
    after: bool | int | str | None
    expanded: bool = Field(description="这一项扩大了权限")


class PermissionDiffOut(BaseSchema):
    """和当前安装的版本比。"""

    base_version: str
    expanded: bool = Field(description="有一项扩大就算")
    changes: list[PermissionChangeOut]
