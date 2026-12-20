"""用户名规则（设计 2.6）：登录、接口建号、命令行建号共用这一份。

不依赖其他业务模块：auth_service、bootstrap、schemas 都从这里导入，不会互相循环导入。
"""

from __future__ import annotations

import re

# 归一化之后的用户名：字母或数字开头，3–64 位，只含小写字母、数字和 . _ -
USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}")
USERNAME_RULE = "用户名只能包含小写字母、数字和 . _ -，以字母或数字开头，长 3–64 位"


def normalize_username(raw: str) -> str:
    """去首尾空白、转小写；登录与建号用同一种归一化。"""
    return raw.strip().lower()


def is_username(name: str) -> bool:
    """name 已归一化：是否符合用户名规则。"""
    return USERNAME_RE.fullmatch(name) is not None
