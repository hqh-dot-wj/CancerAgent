"""资源动作与授权修改规则（纯函数，无 I/O）。

调用方先查出本人、所在部门（含上级）、全员三类主体在资源上的最高授权级别 granted
（没有任何授权为 None），再交给这里推导。所有者由 ref.owner_id 判断，不落授权表。
"""

from __future__ import annotations

from app.iam.permissions import (
    ACTION_LEVEL,
    GRANTABLE_LEVELS,
    MANAGE_ANY_ACTIONS,
    MANAGE_ANY_PERMISSION,
    OWNERLESS_RESOURCE_TYPES,
    READ_ANY_ACTIONS,
    READ_ANY_PERMISSION,
    TYPE_MANAGE_PERMISSION,
    Level,
    ResourceType,
    SubjectType,
    resource_actions,
)
from app.iam.ports import GrantRecord
from app.iam.principal import Principal
from app.iam.resources import ResourceRef

GRANT_ACTION = "grant"


def required_level(resource_type: ResourceType, action: str) -> Level:
    """动作要求的最低级别。未知动作抛 ValueError：拼错的动作名要当场暴露，不能悄悄变成拒绝。"""
    levels = ACTION_LEVEL[resource_type]
    if action not in levels:
        raise ValueError(f"资源类型 {resource_type.value} 没有动作: {action}")
    return levels[action]


def lowest_grantable_level(resource_type: ResourceType) -> Level:
    return min(GRANTABLE_LEVELS[resource_type])


def highest_grantable_level(resource_type: ResourceType) -> Level:
    """授权行最多能给到的级别。所有者动作（转移、删除）只能来自 owner_id，不能来自授权行。"""
    return max(GRANTABLE_LEVELS[resource_type])


def is_owner(principal: Principal, ref: ResourceRef) -> bool:
    """无所有者资源即使带了 owner_id 也不认，解析器写错时不会凭空多出一个所有者。"""
    if ref.resource_type in OWNERLESS_RESOURCE_TYPES or ref.owner_id is None:
        return False
    return ref.owner_id == principal.user_id


def effective_level(principal: Principal, ref: ResourceRef, granted: Level | None) -> Level | None:
    """所有者为 OWNER；否则为授权级别，并截到该类可授的最高级别（脏数据不能放大权限）。"""
    if is_owner(principal, ref):
        return Level.OWNER
    if granted is None:
        return None
    return Level(min(granted, highest_grantable_level(ref.resource_type)))


def _holds(principal: Principal, code: str | None) -> bool:
    return code is not None and principal.has(code)


def type_wide_actions(principal: Principal, resource_type: ResourceType) -> frozenset[str]:
    """不看级别、对该类每个资源都有的动作，即设计 2.2 的第 1、4、5、6 步。

    列表可见性据此判断「整类可见」，与单个资源的判断同源，两边不会对不上。
    """
    every = resource_actions(resource_type)
    # 1 超级管理员、4 tool.manage / model.manage：该类全部动作
    if principal.is_super_admin or _holds(principal, TYPE_MANAGE_PERMISSION.get(resource_type)):
        return every
    actions: set[str] = set()
    # 5 manage_any：授权、转移、删除（能管不能看）
    if _holds(principal, MANAGE_ANY_PERMISSION.get(resource_type)):
        actions |= MANAGE_ANY_ACTIONS
    # 6 read_any：查看
    if _holds(principal, READ_ANY_PERMISSION.get(resource_type)):
        actions |= READ_ANY_ACTIONS
    return every & actions


def level_actions(resource_type: ResourceType, level: Level | None) -> frozenset[str]:
    """设计 2.2 第 3 步：要求级别不超过有效级别的动作。"""
    if level is None:
        return frozenset()
    return frozenset(name for name, need in ACTION_LEVEL[resource_type].items() if need <= level)


def allowed_actions(
    principal: Principal, ref: ResourceRef, granted: Level | None
) -> frozenset[str]:
    """当前登录人对资源能做的全部动作（设计 2.2）；为空表示资源对他「不存在」。

    第 2、3 步由级别推出，第 1、4、5、6 步由权限码推出（type_wide_actions），取并集。
    """
    level = effective_level(principal, ref, granted)
    return level_actions(ref.resource_type, level) | type_wide_actions(principal, ref.resource_type)


# ---------------------------------------------------------------- 授权修改（设计 2.4）


def is_full_granter(principal: Principal, ref: ResourceRef) -> bool:
    """完全授权人：可授该类全部可授级别，可改、可删任何一行。"""
    rtype = ref.resource_type
    return (
        principal.is_super_admin
        or is_owner(principal, ref)
        or _holds(principal, MANAGE_ANY_PERMISSION.get(rtype))
        or _holds(principal, TYPE_MANAGE_PERMISSION.get(rtype))
    )


def grantable_levels(
    principal: Principal, ref: ResourceRef, granted: Level | None
) -> tuple[Level, ...]:
    """当前登录人能授出的级别；没有 grant 动作时为空。"""
    levels = GRANTABLE_LEVELS[ref.resource_type]
    if is_full_granter(principal, ref):
        return levels
    if GRANT_ACTION not in allowed_actions(principal, ref, granted):
        return ()
    # 非所有者的「管理」级被授权人：只能授比「管理」低的级别
    return tuple(level for level in levels if level < Level.MANAGE)


def can_set_grant(
    principal: Principal,
    ref: ResourceRef,
    granted: Level | None,
    *,
    existing: GrantRecord | None,
    new_level: Level,
) -> bool:
    """新增或修改一行授权。existing 为该主体在此资源上的现有授权行。"""
    if existing is not None and not _same_resource(ref, existing):
        return False
    if new_level not in grantable_levels(principal, ref, granted):
        return False
    if existing is None or is_full_granter(principal, ref):
        return True
    return not _is_others_manage_row(principal, existing)


def can_remove_grant(
    principal: Principal,
    ref: ResourceRef,
    granted: Level | None,
    *,
    existing: GrantRecord,
) -> bool:
    """删除一行授权。「管理」级被授权人可以删自己那一行，不能删别人的「管理」行。"""
    if not _same_resource(ref, existing):
        return False
    if is_full_granter(principal, ref):
        return True
    if GRANT_ACTION not in allowed_actions(principal, ref, granted):
        return False
    return not _is_others_manage_row(principal, existing)


def _same_resource(ref: ResourceRef, grant: GrantRecord) -> bool:
    """授权行必须属于正在操作的资源，防止调用方把别的资源的行传进来。"""
    return grant.resource_type == ref.resource_type and grant.resource_id == ref.resource_id


def _is_others_manage_row(principal: Principal, grant: GrantRecord) -> bool:
    """别人的「管理」行。部门、全员的行影响的不止他一个人，也算别人的。"""
    own = grant.subject.type == SubjectType.USER and grant.subject.id == principal.user_id
    return grant.level >= Level.MANAGE and not own
