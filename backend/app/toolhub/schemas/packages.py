"""安装、升级、切换版本和技能内容的接口模型（docs/design/store-v1.md 7.2–7.7、12.2）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import ConfigDict, Field

from app.core.errors import ProblemDetail
from app.core.schemas import BaseSchema
from app.toolhub.enums import PackageVersionStatus, RiskLevel, ToolType
from app.toolhub.schemas.common import DefinitionHash, ToolhubInput
from app.toolhub.schemas.package_permissions import PermissionDiffOut, PermissionSummaryOut
from app.toolhub.schemas.package_summary import PackageRevocationOut
from app.toolhub.schemas.store import StorePublisherOut, StoreVersionItem
from app.toolhub.schemas.tools import ToolName
from app.toolhub.tables import PACKAGE_ID_MAX_LENGTH, PACKAGE_VERSION_MAX_LENGTH

PackageId = Annotated[str, Field(min_length=1, max_length=PACKAGE_ID_MAX_LENGTH)]
PackageVersion = Annotated[str, Field(min_length=1, max_length=PACKAGE_VERSION_MAX_LENGTH)]


class PackageVersionIn(ToolhubInput):
    """升级、切换：permissions_sha256 是页面上确认过的那份权限的摘要值。"""

    version: PackageVersion
    permissions_sha256: DefinitionHash


class PackageInstallIn(PackageVersionIn):
    package_id: PackageId
    name: ToolName | None = Field(default=None, description="不填时用包的显示名（截到 50 个字）")


class PackageIssueOut(BaseSchema):
    """包不合规的一处；code、path 的写法见 docs/api/agentpkg/README.md。"""

    code: str
    path: str
    message: str


class PackageProblem(ProblemDetail):
    issues: list[PackageIssueOut] | None = Field(
        default=None, description="只有 PACKAGE_INVALID 带，最多 20 项"
    )


class PackageVersionItem(BaseSchema):
    """保留着的一个版本。permissions_sha256、changes 供切换前确认。"""

    version: str
    status: PackageVersionStatus
    risk: RiskLevel
    permissions_sha256: str
    changes: PermissionDiffOut | None = Field(description="和当前版本比；当前版本自己为空")
    revocation: PackageRevocationOut | None
    installed_by: str
    installed_at: datetime


class ToolPackageOut(BaseSchema):
    """GET /tools/{id}/package。"""

    package_id: str
    type: ToolType
    display_name: str
    summary: str
    license: str
    homepage: str | None
    publisher: StorePublisherOut | None = Field(description="目录里已经没有这个包时为空")
    version: str
    risk: RiskLevel
    permissions: PermissionSummaryOut
    permissions_sha256: str
    versions: list[PackageVersionItem] = Field(description="后装的在前，含当前版本")
    upgrades: list[StoreVersionItem] = Field(description="目录里更高的已发布版本，高的在前")
    web_url: str | None = Field(description="仓库页面上这个包的地址")


class SkillFileOut(BaseSchema):
    path: str = Field(description="相对技能目录")
    size: int
    is_text: bool


class ToolSkillOut(BaseSchema):
    """SKILL.md 和技能目录的文件列表；body 是去掉 frontmatter 的正文，按纯文本显示。"""

    model_config = ConfigDict(str_strip_whitespace=False)  # 正文原样给

    name: str
    description: str
    body: str
    license: str | None
    compatibility: str | None
    metadata: dict[str, str]
    allowed_tools: str | None
    files: list[SkillFileOut]


class SkillFileContentOut(SkillFileOut):
    """text 为空：是二进制文件。"""

    model_config = ConfigDict(str_strip_whitespace=False)  # 内容原样给，首尾的空白也留着

    text: str | None
    truncated: bool
