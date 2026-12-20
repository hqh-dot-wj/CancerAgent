"""多个接口共用的简要引用模型。"""

from __future__ import annotations

from app.core.schemas import BaseSchema
from app.iam.permissions import SubjectType


class UserBrief(BaseSchema):
    id: str
    username: str
    display_name: str


class GroupBrief(BaseSchema):
    id: str
    name: str


class RoleBrief(BaseSchema):
    id: str
    name: str
    is_system: bool


class SubjectOut(BaseSchema):
    """授权主体的展示信息：detail 对用户是用户名，对部门是上级路径（如「研发中心 / 平台部」）。"""

    subject_type: SubjectType
    subject_id: str
    name: str
    detail: str | None = None
