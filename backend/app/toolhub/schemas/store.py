"""仓库目录和同步状态的接口模型（docs/design/store-v1.md 第 6 节、7.7、12.1）。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import ConfigDict, Field

from app.core.schemas import BaseSchema
from app.toolhub.enums import InstallBlock, RiskLevel, StoreSyncError, StoreVersionStatus, ToolType
from app.toolhub.schemas.package_permissions import PermissionDiffOut, PermissionSummaryOut
from app.toolhub.schemas.package_summary import PackageRevocationOut


class StoreSyncHealth(StrEnum):
    """never：还没同步成功过；failed：最近一次失败，目录还没过期；expired：元数据过期。"""

    NEVER = "never"
    OK = "ok"
    FAILED = "failed"
    EXPIRED = "expired"


class StoreRevocationOut(PackageRevocationOut):
    """装过的版本被吊销。"""

    tool_id: str
    tool_name: str
    version: str
    current: bool = Field(description="是当前版本，工具已经因此停用")


class StoreStatusOut(BaseSchema):
    health: StoreSyncHealth
    syncing: bool = Field(description="有一次同步正在跑")
    last_attempt_at: datetime | None
    last_success_at: datetime | None
    expires_at: datetime | None = Field(description="信任的元数据最早的过期时间")
    last_error_code: StoreSyncError | None
    last_error_message: str | None
    recent_revocations: list[StoreRevocationOut] = Field(description="最近 30 天的，最多 5 条")
    web_url: str | None = Field(description="仓库页面的地址")


class StorePublisherOut(BaseSchema):
    name: str
    display_name: str


class StoreInstalledOut(BaseSchema):
    tool_id: str
    version: str


class StorePackageItem(BaseSchema):
    """目录里的一个包。没有正式版的包（只有预发布）不进列表。"""

    id: str
    type: ToolType
    display_name: str
    summary: str
    publisher: StorePublisherOut
    latest_version: str | None = Field(description="最新的正式版")
    risk: RiskLevel | None = Field(description="最新正式版的风险等级")
    updated_at: datetime
    has_icon: bool = Field(description="最新正式版有图标")
    installed: StoreInstalledOut | None
    update_available: bool = Field(description="装着的版本低于最新的正式版")


class StoreVersionItem(BaseSchema):
    """已发布或已撤回的版本；吊销的不列。"""

    version: str
    status: StoreVersionStatus
    prerelease: bool
    risk: RiskLevel
    published_at: datetime


class StorePackageOut(StorePackageItem):
    versions: list[StoreVersionItem] = Field(description="版本号高的在前")
    web_url: str | None = Field(description="仓库页面上这个包的地址")


class InstallBlockOut(BaseSchema):
    code: InstallBlock
    message: str


class StoreVersionOut(StoreVersionItem):
    """changes 是和当前安装的版本比，没装过时为空。"""

    package_id: str
    type: ToolType
    platform: str
    size: int
    sha256: str
    permissions: PermissionSummaryOut
    permissions_sha256: str
    has_readme: bool
    has_icon: bool
    blocks: list[InstallBlockOut] = Field(
        description="现在不能安装（没装过时）或升级（装过时）的原因；依赖的库到安装时才查"
    )
    changes: PermissionDiffOut | None


class StoreReadmeOut(BaseSchema):
    model_config = ConfigDict(str_strip_whitespace=False)  # 原文：开头的缩进是代码块

    text: str
