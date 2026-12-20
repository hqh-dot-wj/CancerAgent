"""角色、权限目录与角色绑定的业务规则（设计 2.5）。

- 超级管理员角色（is_system）不能改、不能删；只能由超级管理员授予或撤销，只能绑定给用户，
  撤销前确认还剩启用中的超级管理员；
- 防提权：非超级管理员新建、修改（改前 ∪ 改后）、删除角色，以及分配、撤销角色时，
  涉及的权限码必须是自己有效权限的子集；
- 绑定到部门的角色只能含 GROUP_BINDABLE_PERMISSIONS 里的码。改角色、删角色、分配角色时先锁住
  角色行再读权限码和绑定：「改权限」与「分配给部门」互相排队，不会两边各自检查都通过；
- 给用户分配、撤销角色要过账号层级检查（accounts.load_managed_user），不能改自己的角色。

规则产生的 403 先记一条 authz.denied 再抛出；安全相关的 409（系统角色、部门绑定、最后一个
超级管理员）记一条该动作的失败审计（独立事务）；成功的写操作在请求事务里记审计。
角色里不在目录中的权限码（目录删掉的码）已经不起作用：不参与比较，也不再展示。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

from fastapi import Request

from app.core.audit import AuditActor, AuditEvent, AuditSink, record_rejection
from app.core.errors import AppError
from app.iam.accounts import ManagedUser, ensure_super_admin_remains, load_managed_user
from app.iam.deps import record_denial
from app.iam.errors import bad_request, conflict, forbidden, groups_not_found
from app.iam.permissions import (
    PERMISSION_CODES,
    SUPER_ADMIN_ROLE_ID,
    Subject,
    SubjectType,
    is_role_group_bindable,
    non_group_bindable,
)
from app.iam.ports import (
    BindingCounts,
    BindingRecord,
    DuplicateError,
    IamStore,
    NewRole,
    RolePatch,
    RoleRecord,
)
from app.iam.principal import Principal
from app.iam.schemas.roles import (
    BindingOut,
    RoleCreateIn,
    RoleOut,
    RoleUpdateIn,
    UserRolesIn,
    UserRolesOut,
    role_brief,
)
from app.iam.subjects import describe_subjects, describe_users

IAM_CATEGORY = "iam"
ROLE_RESOURCE = "role"
USER_RESOURCE = "user"

ROLE_NOT_FOUND = "ROLE_NOT_FOUND"
ROLE_NAME_TAKEN = "ROLE_NAME_TAKEN"
UNKNOWN_PERMISSION = "UNKNOWN_PERMISSION"
SYSTEM_ROLE_IMMUTABLE = "SYSTEM_ROLE_IMMUTABLE"
PRIVILEGE_ESCALATION = "PRIVILEGE_ESCALATION"
SUPER_ADMIN_ONLY = "SUPER_ADMIN_ONLY"
GROUP_BINDING_NOT_ALLOWED = "GROUP_BINDING_NOT_ALLOWED"
GROUP_BINDING_CONFLICT = "GROUP_BINDING_CONFLICT"

CODE_SEPARATOR = "、"
NO_BINDINGS = BindingCounts(users=0, groups=0)


@dataclass(frozen=True, slots=True)
class RoleContext:
    """一次角色操作用到的依赖。request 只给拒绝审计用（记下方法与路由）。"""

    store: IamStore
    audit: AuditSink
    principal: Principal
    request: Request

    def actor(self) -> AuditActor:
        p = self.principal
        return AuditActor(
            p.user_id, actor_name=p.display_name, ip=p.client_ip, user_agent=p.user_agent
        )


def catalog_codes(codes: Iterable[str]) -> frozenset[str]:
    """只保留目录里的权限码：目录删掉的码已经不起作用，不参与规则比较。"""
    return PERMISSION_CODES.intersection(codes)


# ---------------------------------------------------------------- 读取


async def list_roles(store: IamStore) -> list[RoleOut]:
    """系统角色在前，其余按创建时间。"""
    roles = await store.list_roles()
    counts = await store.count_bindings_by_role()
    return [RoleOut.from_record(role, counts.get(role.id, NO_BINDINGS)) for role in roles]


async def list_role_bindings(store: IamStore, role_id: str) -> list[BindingOut]:
    role = await _load_role(store, role_id)
    bindings = await store.list_role_bindings(role.id)
    if not bindings:
        return []
    subjects = await describe_subjects(store, [b.subject for b in bindings])
    granters = await describe_users(store, [b.granted_by for b in bindings if b.granted_by])
    return [
        BindingOut(
            subject=subjects[b.subject],
            granted_by=granters.get(b.granted_by) if b.granted_by else None,
            granted_at=b.granted_at,
        )
        for b in bindings
    ]


# ---------------------------------------------------------------- 角色增删改


async def create_role(ctx: RoleContext, data: RoleCreateIn) -> RoleOut:
    codes = _validated_codes(data.permissions)
    await _ensure_within_own(ctx, codes, role_id=None, role_name=data.name)
    new_role = NewRole(
        name=data.name,
        description=data.description,
        permissions=codes,
        created_by=ctx.principal.user_id,
    )
    try:
        role = await ctx.store.create_role(new_role)
    except DuplicateError as exc:
        raise _role_name_taken() from exc
    summary = {"permissions": sorted(codes)}
    await ctx.audit.record(_role_event(ctx, "iam.role.create", role, summary))
    return RoleOut.from_record(role, NO_BINDINGS)


async def update_role(ctx: RoleContext, role_id: str, data: RoleUpdateIn) -> RoleOut:
    """只改真正变了的字段；什么都没变时不写库、不记审计。部门绑定数在锁住角色行之后才数。"""
    role = await _load_editable_role(ctx, role_id, "iam.role.update")
    after = role.permissions if data.permissions is None else _validated_codes(data.permissions)
    await _ensure_within_own(ctx, role.permissions | after, role_id=role.id, role_name=role.name)
    patch = _role_patch(role, data, after)
    counts = (await ctx.store.count_bindings_by_role()).get(role.id, NO_BINDINGS)
    if "permissions" in patch and counts.groups:
        await _ensure_still_group_bindable(ctx, role, after)
    if not patch:
        return RoleOut.from_record(role, counts)
    updated = await _save_role_patch(ctx.store, role.id, patch)
    summary = _update_summary(role, patch)
    await ctx.audit.record(_role_event(ctx, "iam.role.update", updated, summary))
    return RoleOut.from_record(updated, counts)


async def delete_role(ctx: RoleContext, role_id: str) -> None:
    """角色的全部绑定随角色一起删除（存储保证）。"""
    role = await _load_editable_role(ctx, role_id, "iam.role.delete")
    await _ensure_within_own(ctx, role.permissions, role_id=role.id, role_name=role.name)
    counts = (await ctx.store.count_bindings_by_role()).get(role.id, NO_BINDINGS)
    if not await ctx.store.delete_role(role.id):
        raise _role_not_found()
    summary = {
        "permissions": sorted(catalog_codes(role.permissions)),
        "user_count": counts.users,
        "group_count": counts.groups,
    }
    await ctx.audit.record(_role_event(ctx, "iam.role.delete", role, summary))


# ---------------------------------------------------------------- 角色绑定


async def add_role_binding(ctx: RoleContext, role_id: str, subject: Subject) -> None:
    """已经绑定时什么都不做，也不重复记审计。先锁住角色行，权限码是锁住之后读的。"""
    role = await _load_role(ctx.store, role_id, for_update=True)
    summary = _subject_summary(subject)
    await _ensure_super_admin_grantor(ctx, role, summary)
    if subject.type == SubjectType.USER:
        await _require_managed_user(ctx, subject.id, {"role_id": role.id})
    elif await ctx.store.get_group(subject.id) is None:
        raise groups_not_found()
    await _ensure_within_own(
        ctx, role.permissions, role_id=role.id, role_name=role.name, summary=summary
    )
    if subject.type == SubjectType.GROUP:
        await _ensure_group_bindable(ctx, role, summary)
    binding = BindingRecord(
        role_id=role.id, subject=subject, granted_by=ctx.principal.user_id, granted_at=_now()
    )
    if await ctx.store.add_role_binding(binding):
        await ctx.audit.record(_role_event(ctx, "iam.role.bind", role, summary))


async def remove_role_binding(ctx: RoleContext, role_id: str, subject: Subject) -> None:
    """没有这条绑定时什么都不做。撤销部门的绑定不要求部门还在（清理残留绑定）。"""
    role = await _load_role(ctx.store, role_id)
    summary = _subject_summary(subject)
    await _ensure_super_admin_grantor(ctx, role, summary)
    managed = None
    if subject.type == SubjectType.USER:
        managed = await _require_managed_user(ctx, subject.id, {"role_id": role.id})
    await _ensure_within_own(
        ctx, role.permissions, role_id=role.id, role_name=role.name, summary=summary
    )
    if managed is not None and role.id == SUPER_ADMIN_ROLE_ID:
        await _ensure_super_admin_remains(ctx, managed, role, summary)
    if await ctx.store.remove_role_binding(role.id, subject):
        await ctx.audit.record(_role_event(ctx, "iam.role.unbind", role, summary))


async def set_user_roles(ctx: RoleContext, user_id: str, data: UserRolesIn) -> UserRolesOut:
    """以请求为准整体替换用户直接绑定的角色。

    先对每个要新增、撤销的角色过一遍规则，全部通过才批量写入：任何一个不通过，什么都不改。
    """
    managed = await _require_managed_user(ctx, user_id)
    wanted = await _load_roles(ctx.store, data.role_ids)
    current = (await ctx.store.list_user_roles([user_id])).get(user_id, [])
    wanted_ids = {role.id for role in wanted}
    current_ids = {role.id for role in current}
    added = [role for role in wanted if role.id not in current_ids]
    removed = [role for role in current if role.id not in wanted_ids]
    subject = Subject(SubjectType.USER, user_id)
    summary = _subject_summary(subject)
    for role in [*added, *removed]:
        await _ensure_super_admin_grantor(ctx, role, summary)
        await _ensure_within_own(
            ctx, role.permissions, role_id=role.id, role_name=role.name, summary=summary
        )
    revoked_super = next((role for role in removed if role.id == SUPER_ADMIN_ROLE_ID), None)
    if revoked_super is not None:
        await _ensure_super_admin_remains(ctx, managed, revoked_super, summary)
    await _apply_user_roles(ctx, subject, added, removed)
    return UserRolesOut(roles=[role_brief(role) for role in wanted])


async def _apply_user_roles(
    ctx: RoleContext, subject: Subject, added: list[RoleRecord], removed: list[RoleRecord]
) -> None:
    """批量写入新增与撤销，每个变动的角色各记一条审计。"""
    if added:
        now = _now()
        await ctx.store.add_role_bindings(
            [BindingRecord(role.id, subject, ctx.principal.user_id, now) for role in added]
        )
    if removed:
        await ctx.store.remove_role_bindings(subject, [role.id for role in removed])
    summary = _subject_summary(subject)
    events = [_role_event(ctx, "iam.role.bind", role, summary) for role in added]
    events += [_role_event(ctx, "iam.role.unbind", role, summary) for role in removed]
    for event in events:
        await ctx.audit.record(event)


# ---------------------------------------------------------------- 规则


async def _denied(
    ctx: RoleContext,
    error: AppError,
    *,
    resource_type: str,
    resource_id: str | None,
    resource_name: str | None = None,
    summary: Mapping[str, Any] | None = None,
) -> AppError:
    """记一条拒绝审计，返回 error 由调用方抛出。"""
    await record_denial(
        ctx.request,
        ctx.audit,
        ctx.principal,
        error_code=error.code,
        summary=summary,
        resource_type=resource_type,
        resource_id=resource_id,
        resource_name=resource_name,
    )
    return error


async def _rejected(
    ctx: RoleContext,
    error: AppError,
    action: str,
    role: RoleRecord,
    *,
    summary: Mapping[str, Any] | None = None,
) -> AppError:
    """安全相关的 409：记一条 action 的失败审计（独立事务），返回 error 由调用方抛出。"""
    event = _role_event(ctx, action, role, summary or {})
    await record_rejection(ctx.audit, event, error_code=error.code)
    return error


async def _ensure_within_own(
    ctx: RoleContext,
    codes: Iterable[str],
    *,
    role_id: str | None,
    role_name: str,
    summary: Mapping[str, Any] | None = None,
) -> None:
    """防提权：涉及的权限码必须是当前登录人有效权限的子集（超级管理员不受限）。"""
    if ctx.principal.is_super_admin:
        return
    missing = sorted(catalog_codes(codes) - ctx.principal.permissions)
    if not missing:
        return
    error = forbidden(
        code=PRIVILEGE_ESCALATION,
        title="不能操作超出自己权限的角色",
        detail=f"缺少权限：{CODE_SEPARATOR.join(missing)}",
    )
    raise await _denied(
        ctx,
        error,
        resource_type=ROLE_RESOURCE,
        resource_id=role_id,
        resource_name=role_name,
        summary={**(summary or {}), "permissions": missing},
    )


async def _ensure_super_admin_grantor(
    ctx: RoleContext, role: RoleRecord, summary: Mapping[str, Any]
) -> None:
    """超级管理员角色只能由超级管理员授予或撤销。"""
    if role.id != SUPER_ADMIN_ROLE_ID or ctx.principal.is_super_admin:
        return
    error = forbidden(code=SUPER_ADMIN_ONLY, title="只有超级管理员可以授予或撤销超级管理员角色")
    raise await _denied(
        ctx,
        error,
        resource_type=ROLE_RESOURCE,
        resource_id=role.id,
        resource_name=role.name,
        summary=summary,
    )


async def _require_managed_user(
    ctx: RoleContext, user_id: str, summary: Mapping[str, Any] | None = None
) -> ManagedUser:
    """目标账号存在、不是自己、权限不高于当前登录人；403 先记拒绝审计。"""
    try:
        return await load_managed_user(ctx.store, ctx.principal, user_id)
    except AppError as exc:
        if exc.status_code == HTTPStatus.FORBIDDEN:
            await _denied(
                ctx, exc, resource_type=USER_RESOURCE, resource_id=user_id, summary=summary
            )
        raise


async def _ensure_super_admin_remains(
    ctx: RoleContext, managed: ManagedUser, role: RoleRecord, summary: Mapping[str, Any]
) -> None:
    """撤销超级管理员角色前确认还剩启用中的；不剩时 409，并记失败审计。"""
    try:
        await ensure_super_admin_remains(ctx.store, managed)
    except AppError as exc:
        await _rejected(ctx, exc, "iam.role.unbind", role, summary=summary)
        raise


async def _ensure_group_bindable(
    ctx: RoleContext, role: RoleRecord, summary: Mapping[str, Any]
) -> None:
    """分配给部门的角色只能含可授予部门的权限码；超级管理员角色只能分配给个人。"""
    if is_role_group_bindable(role.id, role.permissions):
        return
    extra = non_group_bindable(role.permissions)
    detail = f"只能授予个人的权限：{CODE_SEPARATOR.join(extra)}" if extra else None
    error = conflict(GROUP_BINDING_NOT_ALLOWED, "这个角色只能分配给个人，不能分配给部门", detail)
    summary = {**summary, "permissions": extra}
    raise await _rejected(ctx, error, "iam.role.bind", role, summary=summary)


async def _ensure_still_group_bindable(
    ctx: RoleContext, role: RoleRecord, permissions: Iterable[str]
) -> None:
    """已分配给部门的角色，改后的权限码也必须都能授予部门。"""
    extra = non_group_bindable(permissions)
    if not extra:
        return
    detail = f"只能授予个人的权限：{CODE_SEPARATOR.join(extra)}"
    error = conflict(GROUP_BINDING_CONFLICT, "角色已分配给部门，不能加入只能授予个人的权限", detail)
    raise await _rejected(ctx, error, "iam.role.update", role, summary={"permissions": extra})


def _validated_codes(codes: Iterable[str]) -> frozenset[str]:
    wanted = frozenset(codes)
    unknown = sorted(wanted - PERMISSION_CODES)
    if unknown:
        raise bad_request(UNKNOWN_PERMISSION, "权限码不存在", CODE_SEPARATOR.join(unknown))
    return wanted


# ---------------------------------------------------------------- 存储与审计


def _role_not_found(detail: str | None = None) -> AppError:
    return AppError(
        status_code=HTTPStatus.NOT_FOUND, code=ROLE_NOT_FOUND, title="角色不存在", detail=detail
    )


def _role_name_taken() -> AppError:
    return conflict(ROLE_NAME_TAKEN, "角色名已被使用")


async def _load_role(store: IamStore, role_id: str, *, for_update: bool = False) -> RoleRecord:
    role = await store.get_role(role_id, for_update=for_update)
    if role is None:
        raise _role_not_found()
    return role


async def _load_editable_role(ctx: RoleContext, role_id: str, action: str) -> RoleRecord:
    """改、删之前锁住角色行；超级管理员角色 409，并记 action 的失败审计。"""
    role = await _load_role(ctx.store, role_id, for_update=True)
    if role.is_system:
        error = conflict(SYSTEM_ROLE_IMMUTABLE, "超级管理员角色不能修改或删除")
        raise await _rejected(ctx, error, action, role)
    return role


async def _load_roles(store: IamStore, role_ids: Collection[str]) -> list[RoleRecord]:
    """按角色顺序（系统角色在前、其余按创建时间）返回；有不存在的 id 时 404。"""
    wanted = list(dict.fromkeys(role_ids))
    roles = await store.list_roles_by_ids(wanted) if wanted else []
    missing = sorted(set(wanted) - {role.id for role in roles})
    if missing:
        raise _role_not_found(CODE_SEPARATOR.join(missing))
    return roles


async def _save_role_patch(store: IamStore, role_id: str, patch: RolePatch) -> RoleRecord:
    try:
        updated = await store.update_role(role_id, patch)
    except DuplicateError as exc:
        raise _role_name_taken() from exc
    if updated is None:
        raise _role_not_found()
    return updated


def _role_patch(role: RoleRecord, data: RoleUpdateIn, permissions: frozenset[str]) -> RolePatch:
    """只收真正变了的字段。"""
    patch: RolePatch = {}
    if data.name is not None and data.name != role.name:
        patch["name"] = data.name
    if data.description is not None and data.description != role.description:
        patch["description"] = data.description
    if permissions != role.permissions:
        patch["permissions"] = permissions
    return patch


def _update_summary(before: RoleRecord, patch: RolePatch) -> dict[str, Any]:
    summary: dict[str, Any] = {"fields": list(patch)}
    if "name" in patch:
        summary["name"] = {"before": before.name, "after": patch["name"]}
    if "permissions" in patch:
        after = patch["permissions"]
        summary["permissions_added"] = sorted(after - before.permissions)
        summary["permissions_removed"] = sorted(before.permissions - after)
    return summary


def _subject_summary(subject: Subject) -> dict[str, str]:
    return {"subject_type": SubjectType(subject.type).value, "subject_id": subject.id}


def _role_event(
    ctx: RoleContext, action: str, role: RoleRecord, summary: Mapping[str, Any]
) -> AuditEvent:
    return AuditEvent(
        action=action,
        category=IAM_CATEGORY,
        resource_type=ROLE_RESOURCE,
        resource_id=role.id,
        resource_name=role.name,
        summary=summary,
        actor=ctx.actor(),
    )


def _now() -> datetime:
    return datetime.now(tz=UTC)
