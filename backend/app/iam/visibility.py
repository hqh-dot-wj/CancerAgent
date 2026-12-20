"""列表可见性：生成 SQL 条件，由资源模块拼进自己的列表查询，分页和计数才准。

规则与单个资源的 allowed_actions 同源（设计 2.3）：
- 权限码给了整类动作（超级管理员、type_manage、manage_any、read_any）→ true()；
- 否则 所有者 或 存在级别够的授权（本人 / 所在部门含上级 / 全员）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import ColumnElement, SQLColumnExpression, false, or_, select, true, tuple_
from sqlalchemy.orm import aliased

from app.iam.authz import (
    highest_grantable_level,
    lowest_grantable_level,
    required_level,
    type_wide_actions,
)
from app.iam.permissions import OWNERLESS_RESOURCE_TYPES, Level, ResourceType
from app.iam.principal import Principal
from app.iam.tables import ResourceGrantTable


def visible_condition(
    principal: Principal,
    resource_type: ResourceType,
    *,
    id_column: SQLColumnExpression[str],
    owner_column: SQLColumnExpression[str | None] | None,
    action: str | None = None,
) -> ColumnElement[bool]:
    """当前登录人在列表里能看到哪些行。

    action 为 None 时是管理列表（对资源至少有一个动作）；给出 action 时只留能做这个动作的行。
    id_column 是资源表的字符串 id 列；owner_column 是所有者列，无所有者资源（工具、模型）传 None。
    """
    rtype = ResourceType(resource_type)
    need = _required(rtype, action)
    _check_owner_column(rtype, owner_column)
    wide = type_wide_actions(principal, rtype)
    whole_type = bool(wide) if action is None else action in wide
    if whole_type:
        return true()
    branches: list[ColumnElement[bool]] = []
    if owner_column is not None:
        branches.append(owner_column == principal.user_id)
    # 授权行最多给到该类可授的最高级别；要求更高的动作（如转移、删除）只匹配所有者
    if need <= highest_grantable_level(rtype):
        branches.append(_grant_exists(principal, rtype, id_column, need))
    return or_(*branches) if branches else false()


def _required(resource_type: ResourceType, action: str | None) -> Level:
    if action is None:
        return lowest_grantable_level(resource_type)
    return required_level(resource_type, action)


def _check_owner_column(
    resource_type: ResourceType, owner_column: SQLColumnExpression[str | None] | None
) -> None:
    """所有者列必须与资源类型一致：漏传会让所有者看不到自己的资源，多传会凭空多出所有者。"""
    ownerless = resource_type in OWNERLESS_RESOURCE_TYPES
    if ownerless and owner_column is not None:
        raise ValueError(f"{resource_type.value} 没有所有者，owner_column 应为 None")
    if not ownerless and owner_column is None:
        raise ValueError(f"{resource_type.value} 有所有者，必须给出 owner_column")


def _grant_exists(
    principal: Principal,
    resource_type: ResourceType,
    id_column: SQLColumnExpression[str],
    need: Level,
) -> ColumnElement[bool]:
    """EXISTS 子查询按外层资源 id 关联。

    用匿名别名并只关联别名以外的表：外层查询自己 JOIN 了 resource_grant 时，
    子查询也不会被自动关联到外层那张表上。
    """
    grant = aliased(ResourceGrantTable)
    subjects = [(subject.type.value, subject.id) for subject in principal.subjects()]
    return (
        select(grant.resource_id)
        .where(
            grant.resource_type == resource_type.value,
            grant.resource_id == id_column,
            grant.level >= int(need),
            tuple_(grant.subject_type, grant.subject_id).in_(subjects),
        )
        .correlate_except(grant)
        .exists()
    )


# ---------------------------------------------------------------- 不透明的可见范围

_SCOPE_KEY = object()


@dataclass(frozen=True, slots=True)
class VisibleScope:
    """列表可见范围，只能由 visible_scope() 构造。

    资源模块的列表仓储函数以它为必填参数（漏传时 mypy 报错），
    再用 condition() 按自己表的列生成过滤条件。
    """

    resource_type: ResourceType
    action: str | None
    _principal: Principal = field(repr=False)
    _key: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._key is not _SCOPE_KEY:
            raise TypeError("VisibleScope 只能由 visible_scope() 构造")

    def condition(
        self,
        resource_type: ResourceType,
        *,
        id_column: SQLColumnExpression[str],
        owner_column: SQLColumnExpression[str | None] | None,
    ) -> ColumnElement[bool]:
        """resource_type 由仓储写明自己是哪类资源，传错类型的范围时当场报错。"""
        rtype = ResourceType(resource_type)
        if rtype is not self.resource_type:
            raise ValueError(f"可见范围属于 {self.resource_type.value}，不能用于 {rtype.value}")
        return visible_condition(
            self._principal,
            self.resource_type,
            id_column=id_column,
            owner_column=owner_column,
            action=self.action,
        )


def visible_scope(
    principal: Principal, resource_type: ResourceType, *, action: str | None = None
) -> VisibleScope:
    """在服务层构造可见范围；未知 action 在这里就抛 ValueError。"""
    rtype = ResourceType(resource_type)
    _required(rtype, action)
    return VisibleScope(rtype, action, principal, _SCOPE_KEY)
