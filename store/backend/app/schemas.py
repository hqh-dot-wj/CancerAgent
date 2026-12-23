"""各模块共用的请求、响应模型和字段类型。"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field, SecretStr, StringConstraints

from app.columns import (
    EMAIL_MAX_LENGTH,
    NAME_MAX_LENGTH,
    NAMESPACE_MAX_LENGTH,
    PACKAGE_ID_MAX_LENGTH,
)
from app.enums import PackageType

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128
TOTP_PATTERN = r"^[0-9]{6}$"
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
# 不可见字符：控制符、格式符（零宽、双向控制）、代理区、私有区、未分配、行段分隔符
_INVISIBLE = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
# 类别看不出来、显示出来却是空的：组合用连接符，韩文的填充符。和 packages/rules/text.py 里的相同
_FILLERS = frozenset("\u034f\u115f\u1160\u3164\uffa0")


def clean_name(value: str) -> str:
    """显示名：NFC，去掉首尾空格，拒绝不可见字符（和平台的显示名规则相同）。"""
    name = unicodedata.normalize("NFC", value).strip()
    if not name:
        raise ValueError("不能为空")
    return require_visible(name)


def require_visible(value: str) -> str:
    if any(char in _FILLERS or unicodedata.category(char) in _INVISIBLE for char in value):
        raise ValueError("不能有不可见字符")
    return value


def _at_most(length: int) -> Callable[[str], str]:
    """转成小写、NFC 以后可能变长，入库的是转过的，所以转完还要量一遍。"""

    def measure(value: str) -> str:
        if len(value) > length:
            raise ValueError(f"不能超过 {length} 个字符")
        return value

    return measure


DisplayName = Annotated[
    str,
    Field(max_length=NAME_MAX_LENGTH),
    AfterValidator(clean_name),
    AfterValidator(_at_most(NAME_MAX_LENGTH)),
]
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=EMAIL_MAX_LENGTH, pattern=EMAIL_PATTERN
    ),
    AfterValidator(require_visible),
    AfterValidator(_at_most(EMAIL_MAX_LENGTH)),
]
NewPassword = Annotated[
    SecretStr, Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)
]
# 登录时不提示「太短」：长度不对就是密码不对
GivenPassword = Annotated[SecretStr, Field(max_length=PASSWORD_MAX_LENGTH)]
TotpCode = Annotated[str, StringConstraints(pattern=TOTP_PATTERN)]
Namespace = Annotated[str, Field(max_length=NAMESPACE_MAX_LENGTH)]


class PublisherRef(BaseModel):
    name: str
    display_name: str


class PackageRef(BaseModel):
    id: str = Field(max_length=PACKAGE_ID_MAX_LENGTH, description="命名空间/名称")
    type: PackageType
    display_name: str
    publisher: PublisherRef


class AccountRef(BaseModel):
    """操作人。账号删掉了，或者是后台任务，display_name 为空。"""

    id: str
    display_name: str | None
