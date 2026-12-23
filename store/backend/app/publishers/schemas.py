"""发布者、成员和命名空间接口的请求和响应（docs/design/store-v1.md 4.3、4.9）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from app.columns import NAME_MAX_LENGTH
from app.enums import ActiveStatus, MemberRole, NamespaceStatus
from app.publishers.tables import PUBLISHER_NAME_PATTERN
from app.schemas import DisplayName, Email, Namespace

PublisherName = Annotated[
    str, StringConstraints(max_length=NAME_MAX_LENGTH, pattern=PUBLISHER_NAME_PATTERN)
]


class PublisherOut(BaseModel):
    name: str
    display_name: str
    status: ActiveStatus
    member_count: int
    package_count: int
    namespaces: list[str] = Field(description="已认证的命名空间")
    is_new: bool = Field(description="还没有版本通过过人工审核")
    created_at: datetime


class InvitationOut(BaseModel):
    id: str
    email: str
    role: MemberRole
    created_at: datetime
    expires_at: datetime


class InvitationCreatedOut(InvitationOut):
    url: str = Field(description="邀请链接，只在这里出现一次")


class PublisherCreate(BaseModel):
    name: PublisherName
    display_name: DisplayName
    owner_email: Email


class PublisherCreatedOut(BaseModel):
    publisher: PublisherOut
    invitation: InvitationCreatedOut


class PublisherUpdate(BaseModel):
    display_name: DisplayName | None = None
    status: ActiveStatus | None = None


class MemberOut(BaseModel):
    account_id: str
    email: str
    display_name: str
    role: MemberRole
    created_at: datetime


class MembersOut(BaseModel):
    members: list[MemberOut]
    invitations: list[InvitationOut] = Field(description="还没接受、没过期的邀请")


class InvitationCreate(BaseModel):
    """仓库管理员只能邀请 owner。"""

    email: Email
    role: MemberRole


class NamespaceClaim(BaseModel):
    namespace: Namespace


class NamespaceOut(BaseModel):
    name: str
    status: NamespaceStatus
    record_name: str = Field(description="要加 TXT 记录的主机名")
    record_value: str | None = Field(description="TXT 记录的值，验证通过或者收回以后为空")
    verifying: bool = Field(description="验证任务还没跑完")
    claimed_at: datetime
    expires_at: datetime | None = Field(description="申领的到期时间，验证通过以后为空")
    verified_at: datetime | None
    last_checked_at: datetime | None
    last_error: str | None = Field(description="最近一次验证没通过的原因")
