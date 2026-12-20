"""账号管理的公共检查（设计 2.5、2.6）：用户管理、部门成员和角色分配共用，保证几处规则一致。

- load_managed_user：目标存在、不是自己（可放开）、权限不高于操作人；
- ensure_manageable：一批目标账号都不高于操作人（部门成员增删用，一次批量查询）；
- ensure_super_admin_remains：目标即将不再是启用中的超级管理员时，确认不是最后一个。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from app.core.errors import AppError
from app.iam.errors import conflict, forbidden, not_found
from app.iam.ports import IamStore, UserRecord
from app.iam.principal import (
    EffectiveAccess,
    Principal,
    can_manage_account,
    load_combined_access,
    load_effective_access,
)

USER_NOT_FOUND = "USER_NOT_FOUND"
SELF_MODIFICATION_FORBIDDEN = "SELF_MODIFICATION_FORBIDDEN"
TARGET_OUTRANKS_ACTOR = "TARGET_OUTRANKS_ACTOR"
LAST_SUPER_ADMIN = "LAST_SUPER_ADMIN"


@dataclass(frozen=True, slots=True)
class ManagedUser:
    """通过层级检查的目标账号，access 是他当前的有效权限（不看账号状态）。"""

    user: UserRecord
    access: EffectiveAccess


def target_outranks_actor() -> AppError:
    return forbidden(code=TARGET_OUTRANKS_ACTOR, title="不能管理权限比你高的账号")


async def load_managed_user(
    store: IamStore, actor: Principal, user_id: str, *, allow_self: bool = False
) -> ManagedUser:
    """取操作人能管理的账号。

    不存在或已删除 → 404 USER_NOT_FOUND；是自己且不允许 → 403 SELF_MODIFICATION_FORBIDDEN；
    权限高于操作人（或是超级管理员而操作人不是）→ 403 TARGET_OUTRANKS_ACTOR。
    """
    user = await store.get_user(user_id)
    if user is None or user.deleted_at is not None:
        raise not_found(code=USER_NOT_FOUND, title="用户不存在")
    if user.id == actor.user_id and not allow_self:
        raise forbidden(code=SELF_MODIFICATION_FORBIDDEN, title="不能对自己执行此操作")
    access = await load_effective_access(store, user.id)
    if not can_manage_account(actor, access):
        raise target_outranks_actor()
    return ManagedUser(user=user, access=access)


async def ensure_manageable(store: IamStore, actor: Principal, user_ids: Collection[str]) -> None:
    """一批目标账号都不能高于操作人（规则同 load_managed_user），有一个不满足就 403。

    按并集一次判断（见 load_combined_access），不逐个加载；超级管理员能管理所有人，不查库。
    """
    if actor.is_super_admin or not user_ids:
        return
    if not can_manage_account(actor, await load_combined_access(store, user_ids)):
        raise target_outranks_actor()


async def ensure_super_admin_remains(store: IamStore, target: ManagedUser) -> None:
    """目标即将不再是启用中的超级管理员（停用、删除、撤销超级管理员角色）前调用。

    他本来就不计入（不是超级管理员或已停用）时直接通过；否则加锁后重新计数，
    剩下不到一个就 409 LAST_SUPER_ADMIN。
    """
    if not target.access.is_super_admin or not target.user.is_active:
        return
    await store.lock_super_admins()
    if await store.count_active_super_admins() <= 1:
        raise conflict(code=LAST_SUPER_ADMIN, title="至少要保留一个启用中的超级管理员")
