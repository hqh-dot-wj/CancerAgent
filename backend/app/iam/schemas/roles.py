"""角色、权限目录与角色绑定接口的请求与响应模型（设计 5.4）。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints

from app.core.schemas import BaseSchema
from app.iam.permissions import (
    GROUP_BINDABLE_PERMISSIONS,
    PERMISSION_CODES,
    PERMISSIONS,
    Subject,
    SubjectType,
    is_role_group_bindable,
)
from app.iam.ports import BindingCounts, RoleRecord
from app.iam.schemas.common import RoleBrief, SubjectOut, UserBrief
from app.iam.schemas.names import NAME_RULE, TEXT_RULE

# 与表的列宽一致（role.name、role.description、各 id 列、role_permission.permission）
ROLE_NAME_MAX_LENGTH = 64
ROLE_DESCRIPTION_MAX_LENGTH = 255
ID_MAX_LENGTH = 64
PERMISSION_CODE_MAX_LENGTH = 64
# 请求里列表的长度上限：权限目录和角色都只有几十个，留足余量即可
LIST_MAX_ITEMS = 100

# 名称、描述先规范化再校验长度，不能含不可见字符（见 app.iam.schemas.names）；描述可以换行
RoleName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=ROLE_NAME_MAX_LENGTH),
    NAME_RULE,
]
RoleDescription = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=ROLE_DESCRIPTION_MAX_LENGTH),
    TEXT_RULE,
]
PermissionCode = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=PERMISSION_CODE_MAX_LENGTH),
]
EntityId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=ID_MAX_LENGTH)
]
PermissionList = Annotated[list[PermissionCode], Field(max_length=LIST_MAX_ITEMS)]
RoleIdList = Annotated[list[EntityId], Field(max_length=LIST_MAX_ITEMS)]


class PermissionOut(BaseSchema):
    """group_bindable：含这个码的角色还能不能分配给部门（前端据此提示或禁用）。"""

    code: str
    label: str
    group: str
    group_bindable: bool

    @classmethod
    def catalog(cls) -> list[PermissionOut]:
        """权限码目录，按目录顺序。"""
        return [
            cls(
                code=p.code,
                label=p.label,
                group=p.group,
                group_bindable=p.code in GROUP_BINDABLE_PERMISSIONS,
            )
            for p in PERMISSIONS
        ]


class RoleOut(BaseSchema):
    """permissions 已排序；超级管理员为空数组（前端按 is_system 显示「全部权限」）。

    group_bindable：能否分配给部门（超级管理员和含只能授予个人的码的角色不能）。
    """

    id: str
    name: str
    description: str
    is_system: bool
    permissions: list[str]
    group_bindable: bool
    user_count: int
    group_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, role: RoleRecord, counts: BindingCounts) -> RoleOut:
        """目录里已经删掉的码不再起作用，也不展示（前端回传时才不会被判成未知权限码）。"""
        codes = [] if role.is_system else sorted(PERMISSION_CODES.intersection(role.permissions))
        return cls(
            id=role.id,
            name=role.name,
            description=role.description,
            is_system=role.is_system,
            permissions=codes,
            group_bindable=is_role_group_bindable(role.id, role.permissions),
            user_count=counts.users,
            group_count=counts.groups,
            created_at=role.created_at,
            updated_at=role.updated_at,
        )


def role_brief(role: RoleRecord) -> RoleBrief:
    return RoleBrief(id=role.id, name=role.name, is_system=role.is_system)


class RoleCreateIn(BaseSchema):
    name: RoleName
    description: RoleDescription = ""
    permissions: PermissionList = Field(default_factory=list)


class RoleUpdateIn(BaseSchema):
    """只改给出的字段；permissions 给出时整体替换。"""

    name: RoleName | None = None
    description: RoleDescription | None = None
    permissions: PermissionList | None = None


class BindingSubjectType(StrEnum):
    """角色只能绑定给用户或部门，不能绑定给全员。"""

    USER = "user"
    GROUP = "group"

    def subject(self, subject_id: str) -> Subject:
        return Subject(SubjectType(self.value), subject_id)


class BindingIn(BaseSchema):
    subject_type: BindingSubjectType
    subject_id: EntityId

    def to_subject(self) -> Subject:
        return self.subject_type.subject(self.subject_id)


class BindingOut(BaseSchema):
    subject: SubjectOut
    granted_by: UserBrief | None = None
    granted_at: datetime


class UserRolesIn(BaseSchema):
    """用户直接绑定的全部角色，整体替换；空数组表示撤销全部直接绑定的角色。"""

    role_ids: RoleIdList


class UserRolesOut(BaseSchema):
    roles: list[RoleBrief]
