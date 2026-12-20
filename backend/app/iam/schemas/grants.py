"""资源授权接口的请求与响应模型（设计 5.5）。

级别一律是整数（1 查看、2 使用、3 编辑、4 管理、5 所有者），前端用 LEVEL_LABELS 显示。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from app.core.schemas import BaseSchema
from app.iam.permissions import Level, ResourceType, SubjectType
from app.iam.schemas.common import SubjectOut, UserBrief

# 与 resource_grant.subject_id、app_user.id 的列宽一致
SUBJECT_ID_MAX_LENGTH = 64


class GrantIn(BaseSchema):
    """新增或修改一个主体的授权；全员的 subject_id 固定为 '*'。"""

    subject_type: SubjectType
    subject_id: str = Field(min_length=1, max_length=SUBJECT_ID_MAX_LENGTH)
    level: Level


class TransferIn(BaseSchema):
    new_owner_id: str = Field(min_length=1, max_length=SUBJECT_ID_MAX_LENGTH)


class GrantResourceOut(BaseSchema):
    resource_type: ResourceType
    resource_id: str
    name: str | None = None


class GrantOut(BaseSchema):
    """一行授权。editable、removable 按设计 2.4 对当前登录人计算。"""

    subject: SubjectOut
    level: Level
    granted_by: UserBrief | None = None
    granted_at: datetime
    editable: bool
    removable: bool


class GrantListOut(BaseSchema):
    """资源的授权列表。owner 对无所有者的资源（工具、模型）为 null。"""

    resource: GrantResourceOut
    owner: UserBrief | None = None
    my_actions: list[str]
    grantable_levels: list[Level]
    can_grant_everyone: bool
    items: list[GrantOut]
