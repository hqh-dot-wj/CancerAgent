"""ToolOut.package：从仓库装的工具的摘要（docs/design/store-v1.md 7.1、12.2）。

和 packages.py 分开放：tools.py 要用这里的，packages.py 又要用 tools.py 里的名称类型。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from app.core.schemas import BaseSchema
from app.toolhub.enums import RevokeReason, RiskLevel
from app.toolhub.schemas.function_config import FunctionConfigOut


class PackageRevocationOut(BaseSchema):
    reason: RevokeReason
    note: str | None = Field(description="仓库人员写的说明")
    revoked_at: datetime


class PackageToolOut(BaseSchema):
    package_id: str
    version: str = Field(description="当前版本")
    risk: RiskLevel
    latest_version: str | None = Field(description="目录里更高的正式版；没有更高的时为空")
    withdrawn: bool = Field(description="当前版本已被撤回：照常能用，不能新装")
    revocation: PackageRevocationOut | None = Field(description="当前版本被吊销时才有")
    config: FunctionConfigOut | None = Field(description="工具级的配置；per_binding 的工具为空")
