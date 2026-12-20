"""用户与会话管理接口的请求、响应模型（设计 5.2）。

用户名在这里归一化再校验格式，进入服务层和存储时已是规范形式。归一化与格式只有一份：
app.iam.usernames，登录和命令行建号也用它。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated

from pydantic import Field, field_validator

from app.core.schemas import BaseSchema
from app.iam.permissions import SUPER_ADMIN_ROLE_ID
from app.iam.ports import GroupRecord, RoleRecord, SessionRecord, UserRecord, UserStatus
from app.iam.schemas.common import GroupBrief, RoleBrief
from app.iam.schemas.names import NAME_RULE
from app.iam.usernames import USERNAME_RULE, is_username, normalize_username

ID_MAX_LENGTH = 64
DISPLAY_NAME_MAX_LENGTH = 128
EMAIL_MAX_LENGTH = 255
USERNAME_INPUT_MAX_LENGTH = 128
USER_GROUPS_MAX = 100

# 与命令行建号的提示一致
# 只挡明显填错的值；真实可达性由发信环节验证
_EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

EntityId = Annotated[str, Field(min_length=1, max_length=ID_MAX_LENGTH)]
# 先规范化再校验长度，不能含不可见字符（见 app.iam.schemas.names）
DisplayName = Annotated[str, Field(min_length=1, max_length=DISPLAY_NAME_MAX_LENGTH), NAME_RULE]


def _checked_email(value: str | None) -> str | None:
    """空串按未填处理；其余必须像一个邮箱地址。"""
    if value is None or not value.strip():
        return None
    email = value.strip()
    if not _EMAIL_PATTERN.fullmatch(email):
        raise ValueError("邮箱格式不正确")
    return email


class UserOut(BaseSchema):
    """locked 按 locked_until 与当前时间算；groups 为直属部门，roles 为直接绑定的角色。"""

    id: str
    username: str
    display_name: str
    email: str | None
    status: UserStatus
    locked: bool
    must_change_password: bool
    is_super_admin: bool
    last_login_at: datetime | None
    created_at: datetime
    groups: list[GroupBrief]
    roles: list[RoleBrief]

    @classmethod
    def from_record(
        cls,
        user: UserRecord,
        *,
        groups: Sequence[GroupRecord],
        roles: Sequence[RoleRecord],
        now: datetime,
    ) -> UserOut:
        return cls(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            email=user.email,
            status=user.status,
            locked=user.is_locked(now),
            must_change_password=user.must_change_password,
            # 超级管理员只能直接绑定给个人，看直接绑定的角色就够
            is_super_admin=any(role.id == SUPER_ADMIN_ROLE_ID for role in roles),
            last_login_at=user.last_login_at,
            created_at=user.created_at,
            groups=[GroupBrief(id=group.id, name=group.name) for group in groups],
            roles=[RoleBrief(id=r.id, name=r.name, is_system=r.is_system) for r in roles],
        )


class UserCreateIn(BaseSchema):
    username: str = Field(max_length=USERNAME_INPUT_MAX_LENGTH)
    display_name: DisplayName
    email: str | None = Field(default=None, max_length=EMAIL_MAX_LENGTH)
    group_ids: list[EntityId] = Field(default_factory=list, max_length=USER_GROUPS_MAX)

    @field_validator("username")
    @classmethod
    def _username(cls, value: str) -> str:
        username = normalize_username(value)
        if not is_username(username):
            raise ValueError(USERNAME_RULE)
        return username

    @field_validator("email")
    @classmethod
    def _email(cls, value: str | None) -> str | None:
        return _checked_email(value)


class UserUpdateIn(BaseSchema):
    """只改传了的字段：email 传 null 或空串为清空；group_ids 为整体替换直属部门。"""

    display_name: DisplayName | None = None
    email: str | None = Field(default=None, max_length=EMAIL_MAX_LENGTH)
    group_ids: list[EntityId] | None = Field(default=None, max_length=USER_GROUPS_MAX)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str | None) -> str | None:
        return _checked_email(value)


class UserCreatedOut(BaseSchema):
    """initial_password 只在这个响应里出现一次，不进审计、不进日志。"""

    user: UserOut
    initial_password: str


class InitialPasswordOut(BaseSchema):
    initial_password: str


class SessionOut(BaseSchema):
    """current：是否就是发起本次请求的会话。"""

    session_id: str
    created_at: datetime
    last_seen_at: datetime
    ip: str | None
    user_agent: str | None
    current: bool

    @classmethod
    def from_record(cls, record: SessionRecord, *, current_session_id: str | None) -> SessionOut:
        return cls(
            session_id=record.session_id,
            created_at=record.created_at,
            last_seen_at=record.last_seen_at,
            ip=record.ip,
            user_agent=record.user_agent,
            current=record.session_id == current_session_id,
        )
