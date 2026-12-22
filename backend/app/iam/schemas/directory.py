"""选人接口的参数（设计 5.2 末尾）；结果用 app.iam.schemas.common.SubjectOut。

按 id 批量查姓名（knowledge-admin-v2.md 第 2.5 节）：只要求登录，结果只有姓名、用户名、状态。
"""

from __future__ import annotations

from enum import StrEnum

from app.core.schemas import BaseSchema
from app.iam.permissions import SubjectType
from app.iam.ports import UserStatus

DIRECTORY_QUERY_MAX_LENGTH = 64
DIRECTORY_LIMIT_MAX = 50
DIRECTORY_LIMIT_DEFAULT = 20
DIRECTORY_RESOLVE_MAX = 100
USER_ID_MAX_LENGTH = 64


class DirectoryType(StrEnum):
    """只搜一类主体。不含「全员」：它由前端在有权限时自己加。

    加部门成员、选删除用户的转移对象、转移资源所有者都只能选人：混合结果里部门可能占满名额。
    """

    USER = SubjectType.USER.value
    GROUP = SubjectType.GROUP.value


class UserNameOut(BaseSchema):
    """显示上传人、创建人等用：不返回邮箱。已停用的照样返回；查不到的（含已删除）不返回。"""

    id: str
    display_name: str
    username: str
    status: UserStatus
