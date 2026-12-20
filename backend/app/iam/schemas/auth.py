"""登录、当前用户与改密的请求和响应模型（设计 3.6、5.1）。"""

from __future__ import annotations

from pydantic import ConfigDict, Field

from app.core.schemas import BaseSchema
from app.iam.passwords import MAX_PASSWORD_LENGTH

# 用户名本身最长 64；输入放宽一些，首尾带空白也能先归一化再比对
USERNAME_INPUT_MAX_LENGTH = 128


class _PasswordInput(BaseSchema):
    """密码原样保留：BaseSchema 默认去首尾空白，而首尾空格也是密码的一部分。"""

    model_config = ConfigDict(str_strip_whitespace=False)


class LoginIn(_PasswordInput):
    username: str = Field(min_length=1, max_length=USERNAME_INPUT_MAX_LENGTH)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class PasswordChangeIn(_PasswordInput):
    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    # 不设最小长度：太短由密码策略给出带原因的 PASSWORD_POLICY_VIOLATION
    new_password: str = Field(max_length=MAX_PASSWORD_LENGTH)


class MeUserOut(BaseSchema):
    id: str
    username: str
    display_name: str
    email: str | None


class PasswordPolicyOut(BaseSchema):
    min_length: int
    max_length: int


class MeOut(BaseSchema):
    """当前登录人：permissions 为有效权限码（排序），超级管理员为完整目录。"""

    user: MeUserOut
    permissions: list[str]
    is_super_admin: bool
    must_change_password: bool
    password_policy: PasswordPolicyOut
