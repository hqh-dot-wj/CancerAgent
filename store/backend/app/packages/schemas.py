"""包和版本接口的请求和响应（docs/design/store-v1.md 4.5、4.7、4.9）。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.checker.contracts import Finding
from app.enums import (
    CheckResult,
    PackageType,
    ReviewDecision,
    ReviewReason,
    RevokeReason,
    RiskLevel,
    VersionStatus,
)
from app.schemas import AccountRef, PackageRef, PublisherRef


class VersionBrief(BaseModel):
    """pending_status 不为空：撤回、恢复或者吊销已经提交，等新的元数据发布出去。"""

    id: str
    version: str
    status: VersionStatus
    pending_status: VersionStatus | None
    risk: RiskLevel | None = Field(description="结构检查通过以后才有")
    size: int
    sha256: str
    uploaded_by: AccountRef
    created_at: datetime
    published_at: datetime | None


class PackageListItem(BaseModel):
    id: str
    type: PackageType
    display_name: str
    summary: str
    publisher: PublisherRef
    latest: VersionBrief | None = Field(description="最近一次上传的版本")
    updated_at: datetime


class PackageDetail(BaseModel):
    """versions 按上传时间倒序；同一个版本号驳回后重新上传的，只列最近一次。"""

    id: str
    type: PackageType
    display_name: str
    summary: str
    publisher: PublisherRef
    created_at: datetime
    versions: list[VersionBrief]


class UploadOut(BaseModel):
    package: PackageRef
    version: VersionBrief


class CheckReportOut(BaseModel):
    checker: str
    checker_version: str
    result: CheckResult
    findings: list[Finding]
    started_at: datetime
    finished_at: datetime


class ReviewOut(BaseModel):
    """同一个版本号以前驳回过的审核也列出来，version_id 说明是哪一次上传。"""

    id: str
    version_id: str
    reviewer: AccountRef
    decision: ReviewDecision
    comment: str | None
    checklist: list[str]
    created_at: datetime


class ClaimOut(BaseModel):
    account: AccountRef
    until: datetime


class RevocationOut(BaseModel):
    reason: RevokeReason
    note: str | None
    revoked_by: AccountRef
    revoked_at: datetime | None = Field(description="新的元数据发布以后才有")


class VersionDetail(VersionBrief):
    package: PackageRef
    manifest: dict[str, Any] | None = Field(description="清单原样；结构检查通过以后才有")
    permissions: dict[str, Any] | None = Field(description="权限摘要（3.6）")
    permissions_sha256: str | None
    review_reasons: list[ReviewReason]
    checks: list[CheckReportOut]
    reviews: list[ReviewOut]
    claim: ClaimOut | None = Field(description="没人认领，或者认领过期时为空")
    withdrawn_at: datetime | None
    revocation: RevocationOut | None


class FileOut(BaseModel):
    path: str
    size: int
    is_text: bool


class FileContentOut(BaseModel):
    """text 为空：是二进制文件。truncated：文件太大，只给了开头一段。"""

    path: str
    size: int
    is_text: bool
    text: str | None
    truncated: bool


# 取值和顺序见 docs/api/agentpkg/README.md；secret 是要填的密钥配置项
PermissionChangeKind = Literal[
    "risk", "network", "subprocess", "timeout", "memory", "action", "secret", "runtime"
]
PermissionChangeType = Literal["added", "removed", "changed"]


class PermissionChangeOut(BaseModel):
    """name 是域名、操作、配置项或依赖的名字；before、after 只有等级、布尔、数字的变化才有。"""

    kind: PermissionChangeKind
    change: PermissionChangeType
    name: str | None
    before: bool | int | str | None
    after: bool | int | str | None
    expanded: bool


class FileChangeKind(StrEnum):
    ADDED = "added"
    MODIFIED = "modified"
    REMOVED = "removed"


class FileChangeOut(BaseModel):
    path: str
    change: FileChangeKind
    is_text: bool
    before_size: int | None
    after_size: int | None


class ChangesOut(BaseModel):
    """和上一个已发布版本比；base_version 为空说明没有，两个列表都是空的。"""

    base_version: str | None
    permissions: list[PermissionChangeOut]
    files: list[FileChangeOut]


class DiffLineKind(StrEnum):
    CONTEXT = "context"
    ADDED = "added"
    REMOVED = "removed"


class DiffLine(BaseModel):
    kind: DiffLineKind
    old_line: int | None
    new_line: int | None
    text: str


class FileDiffOut(BaseModel):
    """lines 是改动的行和上下各 3 行。too_large：行数太多，没有比较，lines 为空。"""

    path: str
    base_version: str
    lines: list[DiffLine]
    too_large: bool
