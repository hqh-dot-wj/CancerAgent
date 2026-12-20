"""当前登录人（Principal）、有效权限计算与按会话装配 Principal 的加载器。

Principal 每个请求从数据库重新装配：角色、部门调整立即生效，不需要用户重新登录。

经部门（含上级）得到的角色权限只认 GROUP_BINDABLE_PERMISSIONS 里的码，超级管理员角色经部门一律不算：
绑定和改角色时已经按这条规则检查过，这里再兜一次底，数据层万一不一致也不会多给权限。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass

from app.iam.permissions import (
    EVERYONE,
    GROUP_BINDABLE_PERMISSIONS,
    PERMISSION_CODES,
    SUPER_ADMIN_ROLE_ID,
    Subject,
    SubjectType,
)
from app.iam.ports import IamStore, RoleRecord


@dataclass(frozen=True, slots=True)
class Principal:
    """已通过会话校验的当前用户。group_ids 含直属部门及其全部上级部门（授权向下继承）。"""

    user_id: str
    username: str
    display_name: str
    permissions: frozenset[str]
    group_ids: frozenset[str] = frozenset()
    is_super_admin: bool = False
    must_change_password: bool = False
    session_id: str | None = None
    client_ip: str | None = None
    user_agent: str | None = None

    def has(self, code: str) -> bool:
        return self.is_super_admin or code in self.permissions

    def has_all(self, codes: Iterable[str]) -> bool:
        return self.is_super_admin or all(code in self.permissions for code in codes)

    def effective_permissions(self) -> frozenset[str]:
        """超级管理员返回完整目录，其余返回角色权限码的并集。"""
        return PERMISSION_CODES if self.is_super_admin else self.permissions

    def subjects(self) -> tuple[Subject, ...]:
        """参与资源授权匹配的全部主体：本人、所在部门（含上级）、全员。"""
        groups = tuple(Subject(SubjectType.GROUP, gid) for gid in sorted(self.group_ids))
        return (Subject(SubjectType.USER, self.user_id), *groups, EVERYONE)


@dataclass(frozen=True, slots=True)
class EffectiveAccess:
    """某个用户经本人与部门（含上级）获得的全部角色权限，不看账号状态。"""

    group_ids: frozenset[str]
    permissions: frozenset[str]
    is_super_admin: bool


NO_ACCESS = EffectiveAccess(group_ids=frozenset(), permissions=frozenset(), is_super_admin=False)


async def load_effective_access(store: IamStore, user_id: str) -> EffectiveAccess:
    direct_groups = await store.list_user_group_ids(user_id)
    return await _access_through(store, [user_id], direct_groups)


async def load_combined_access(store: IamStore, user_ids: Collection[str]) -> EffectiveAccess:
    """一批用户有效权限的并集，查询次数与人数无关，供批量层级检查用。

    can_manage_account(actor, 并集) 为真，当且仅当对其中每个人都为真：每个人的权限都是并集的子集，
    并集又只是各人权限合起来；其中有超级管理员时并集也是超级管理员。
    """
    ids = list(dict.fromkeys(user_ids))
    if not ids:
        return NO_ACCESS
    groups = await store.list_groups_for_users(ids)
    direct = frozenset(group.id for found in groups.values() for group in found)
    return await _access_through(store, ids, direct)


async def _access_through(
    store: IamStore, user_ids: Collection[str], direct_groups: Collection[str]
) -> EffectiveAccess:
    """本人绑定的角色全部生效；经部门得到的只取可授予部门的码，超级管理员只认绑定给本人的。"""
    group_ids = (
        await store.list_ancestor_group_ids(direct_groups) if direct_groups else frozenset[str]()
    )
    personal = await store.list_roles_for_subjects(
        [Subject(SubjectType.USER, user_id) for user_id in user_ids]
    )
    inherited = (
        await store.list_roles_for_subjects([Subject(SubjectType.GROUP, g) for g in group_ids])
        if group_ids
        else []
    )
    via_groups = _codes(role for role in inherited if role.id != SUPER_ADMIN_ROLE_ID)
    granted = _codes(personal) | (via_groups & GROUP_BINDABLE_PERMISSIONS)
    return EffectiveAccess(
        group_ids=group_ids,
        permissions=granted & PERMISSION_CODES,
        is_super_admin=any(role.id == SUPER_ADMIN_ROLE_ID for role in personal),
    )


def _codes(roles: Iterable[RoleRecord]) -> frozenset[str]:
    return frozenset(code for role in roles for code in role.permissions)


def can_manage_account(actor: Principal, target: EffectiveAccess) -> bool:
    """只能管理权限不高于自己的账号：超级管理员只能由超级管理员管理。"""
    if actor.is_super_admin:
        return True
    if target.is_super_admin:
        return False
    return target.permissions <= actor.permissions


class StorePrincipalLoader:
    """从 IamStore 读取用户、部门（含上级）与角色，装配 Principal。"""

    def __init__(self, store: IamStore) -> None:
        self._store = store

    async def load_principal(
        self,
        user_id: str,
        *,
        session_id: str | None = None,
        client_ip: str | None = None,
        user_agent: str | None = None,
    ) -> Principal | None:
        """用户不存在、已停用或已删除时返回 None。"""
        user = await self._store.get_user(user_id)
        if user is None or not user.is_active:
            return None
        access = await load_effective_access(self._store, user_id)
        return Principal(
            user_id=user.id,
            username=user.username,
            display_name=user.display_name,
            permissions=access.permissions,
            group_ids=access.group_ids,
            is_super_admin=access.is_super_admin,
            must_change_password=user.must_change_password,
            session_id=session_id,
            client_ip=client_ip,
            user_agent=user_agent,
        )
