"""按 id 批量查姓名（设计 5.2 末尾；knowledge-admin-v2.md 第 2.5 节）。

界面上显示上传人、创建人、提交人时用：只要求登录，结果只有姓名、用户名和状态，不含邮箱。

- 去重，按请求里第一次出现的顺序返回；
- 已停用的用户照样返回（历史记录里的人得有名字）；
- 不存在、已删除的不返回，前端退回显示 id。
"""

from __future__ import annotations

from collections.abc import Sequence

from app.iam.ports import UserStore
from app.iam.schemas.directory import UserNameOut

__all__ = ["resolve_user_names"]


async def resolve_user_names(store: UserStore, user_ids: Sequence[str]) -> list[UserNameOut]:
    wanted = list(dict.fromkeys(user_ids))
    if not wanted:
        return []
    users = await store.list_users_by_ids(wanted)
    found = {user.id: user for user in users}
    return [
        UserNameOut(
            id=user.id,
            display_name=user.display_name,
            username=user.username,
            status=user.status,
        )
        for user in (found.get(user_id) for user_id in wanted)
        if user is not None
    ]
