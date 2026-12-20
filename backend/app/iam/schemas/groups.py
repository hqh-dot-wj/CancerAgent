"""部门与成员管理接口的请求、响应模型（设计 5.3）。"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from app.core.schemas import BaseSchema
from app.iam.ports import GroupRecord, UserStatus
from app.iam.schemas.names import GROUP_NAME_RULE
from app.iam.schemas.users import EntityId

GROUP_NAME_MAX_LENGTH = 128
SORT_ORDER_LIMIT = 1_000_000
MEMBERS_ADD_MAX = 200

# 规范化后再校验长度；不能含不可见字符和斜杠（见 app.iam.schemas.names）
GroupName = Annotated[str, Field(min_length=1, max_length=GROUP_NAME_MAX_LENGTH), GROUP_NAME_RULE]
SortOrder = Annotated[int, Field(ge=-SORT_ORDER_LIMIT, le=SORT_ORDER_LIMIT)]


class GroupOut(BaseSchema):
    """member_count 为直属成员数（不含下级部门、不含已删除用户）。"""

    id: str
    name: str
    parent_id: str | None
    sort_order: int
    member_count: int

    @classmethod
    def from_record(cls, group: GroupRecord, *, member_count: int) -> GroupOut:
        return cls(
            id=group.id,
            name=group.name,
            parent_id=group.parent_id,
            sort_order=group.sort_order,
            member_count=member_count,
        )


class GroupCreateIn(BaseSchema):
    name: GroupName
    parent_id: EntityId | None = None
    sort_order: SortOrder = 0


class GroupUpdateIn(BaseSchema):
    """parent_id 显式传 null 表示移到顶层，不传表示不移动（服务层按 model_fields_set 区分）。"""

    name: GroupName | None = None
    sort_order: SortOrder | None = None
    parent_id: EntityId | None = None


class MemberOut(BaseSchema):
    """直接 model_validate(UserRecord)：字段都是用户记录的同名属性。"""

    id: str
    username: str
    display_name: str
    status: UserStatus


class MembersAddIn(BaseSchema):
    user_ids: list[EntityId] = Field(min_length=1, max_length=MEMBERS_ADD_MAX)
