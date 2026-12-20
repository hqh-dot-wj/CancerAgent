"""选人接口的参数（设计 5.2 末尾）；结果用 app.iam.schemas.common.SubjectOut。"""

from __future__ import annotations

from enum import StrEnum

from app.iam.permissions import SubjectType

DIRECTORY_QUERY_MAX_LENGTH = 64
DIRECTORY_LIMIT_MAX = 50
DIRECTORY_LIMIT_DEFAULT = 20


class DirectoryType(StrEnum):
    """只搜一类主体。不含「全员」：它由前端在有权限时自己加。

    加部门成员、选删除用户的转移对象、转移资源所有者都只能选人：混合结果里部门可能占满名额。
    """

    USER = SubjectType.USER.value
    GROUP = SubjectType.GROUP.value
