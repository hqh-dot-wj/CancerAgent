"""用户与会话管理（设计 2.6、5.2）：建号、编辑、停用 / 启用 / 解锁、重置密码、删除、会话、选人。

- 目标存在、不是自己、层级、最后一个超级管理员都走 app.iam.accounts，与角色分配共用一套规则；
- 业务规则导致的 403 记一条 authz.denied（独立事务，请求回滚也留得下）；
- 成功的写操作与业务写入同事务记审计，summary 只放 id、改了哪些字段、非敏感字段的前后值；
- 初始密码只出现在接口响应里：不进审计、不进日志。

请求上下文、审计辅助、翻页游标与部门存在性检查在 app.iam.group_service（两个服务共用）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

from app.core.errors import AppError
from app.core.pagination import CursorPage
from app.iam.accounts import (
    USER_NOT_FOUND,
    ManagedUser,
    ensure_super_admin_remains,
    load_managed_user,
)
from app.iam.errors import bad_request, conflict, not_found
from app.iam.grant_service import INVALID_TRANSFER_TARGET
from app.iam.group_service import (
    AdminContext,
    changes,
    deny,
    ensure_groups_exist,
    next_cursor,
    page_after,
    record_event,
    reject,
    self_forbidden,
)
from app.iam.passwords import generate_initial_password, hash_password
from app.iam.permissions import ResourceType, Subject, SubjectType
from app.iam.ports import (
    DuplicateError,
    IamStore,
    NewUser,
    PageRequest,
    UserFilter,
    UserPatch,
    UserRecord,
    UserStatus,
)
from app.iam.resources import BoundResources
from app.iam.schemas.common import SubjectOut
from app.iam.schemas.directory import DirectoryType
from app.iam.schemas.users import (
    InitialPasswordOut,
    SessionOut,
    UserCreatedOut,
    UserCreateIn,
    UserOut,
    UserUpdateIn,
)
from app.iam.subjects import group_paths, group_subject_out, user_subject_out

USER_RESOURCE = "user"
USERNAME_TAKEN = "USERNAME_TAKEN"
TRANSFER_REQUIRED = "TRANSFER_REQUIRED"
SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
# 审计里只留会话 id 的前几位：够区分同一用户的几个会话，完整 id 不进日志
SESSION_ID_AUDIT_CHARS = 8

RESOURCE_TYPE_LABELS: Mapping[ResourceType, str] = {
    ResourceType.KNOWLEDGE_BASE: "知识库",
    ResourceType.AGENT: "智能体",
    ResourceType.TOOL: "工具",
    ResourceType.MODEL: "模型",
}


def user_not_found() -> AppError:
    return not_found(code=USER_NOT_FOUND, title="用户不存在")


# ---------------------------------------------------------------- 查看


async def user_outs(store: IamStore, users: Sequence[UserRecord]) -> list[UserOut]:
    """直属部门、直接绑定的角色各一次批量查询，不随人数增长。"""
    if not users:
        return []
    ids = [user.id for user in users]
    groups = await store.list_groups_for_users(ids)
    roles = await store.list_user_roles(ids)
    now = datetime.now(UTC)
    return [
        UserOut.from_record(u, groups=groups.get(u.id, []), roles=roles.get(u.id, []), now=now)
        for u in users
    ]


async def user_out(store: IamStore, user: UserRecord) -> UserOut:
    [out] = await user_outs(store, [user])
    return out


async def list_users(
    store: IamStore, filters: UserFilter, *, cursor: str | None, limit: int
) -> CursorPage[UserOut]:
    page = await store.list_users(filters, PageRequest(limit=limit, after=page_after(cursor)))
    return CursorPage[UserOut](
        items=await user_outs(store, page.items),
        next_cursor=next_cursor(page),
        has_more=page.has_more,
        total=page.total,
        total_capped=page.total_capped,
    )


async def get_user(store: IamStore, user_id: str) -> UserOut:
    user = await store.get_user(user_id)
    if user is None:
        raise user_not_found()
    return await user_out(store, user)


# ---------------------------------------------------------------- 公共检查


async def managed_user(ctx: AdminContext, user_id: str, *, allow_self: bool = False) -> ManagedUser:
    """目标存在、不是自己（可放开）、权限不高于操作人；本人与层级的 403 记拒绝审计后原样抛出。"""
    try:
        return await load_managed_user(ctx.store, ctx.principal, user_id, allow_self=allow_self)
    except AppError as exc:
        if exc.status_code == HTTPStatus.FORBIDDEN:
            await deny(ctx, exc, resource_type=USER_RESOURCE, resource_id=user_id)
        raise


async def _write_user(store: IamStore, user_id: str, patch: UserPatch) -> UserRecord:
    """检查通过后、写入之前用户被并发删除时按不存在处理。"""
    updated = await store.update_user(user_id, patch)
    if updated is None:
        raise user_not_found()
    return updated


async def _record_user(
    ctx: AdminContext, action: str, user: UserRecord, summary: Mapping[str, Any]
) -> None:
    await record_event(
        ctx,
        action,
        resource_type=USER_RESOURCE,
        resource_id=user.id,
        resource_name=user.display_name,
        summary=summary,
    )


async def _rejected(
    ctx: AdminContext,
    error: AppError,
    action: str,
    user: UserRecord,
    *,
    summary: Mapping[str, Any] | None = None,
) -> AppError:
    """安全相关的业务拒绝（LAST_SUPER_ADMIN、INVALID_TRANSFER_TARGET）记一条 action 的失败审计。"""
    return await reject(
        ctx,
        error,
        action=action,
        resource_type=USER_RESOURCE,
        resource_id=user.id,
        resource_name=user.display_name,
        summary=summary,
    )


async def _ensure_super_admin_remains(ctx: AdminContext, managed: ManagedUser, action: str) -> None:
    try:
        await ensure_super_admin_remains(ctx.store, managed)
    except AppError as exc:
        raise await _rejected(ctx, exc, action, managed.user) from None


# ---------------------------------------------------------------- 建号与编辑


async def create_user(ctx: AdminContext, data: UserCreateIn, *, min_length: int) -> UserCreatedOut:
    """初始密码强制首次登录修改，只出现在返回值里。"""
    group_ids = list(dict.fromkeys(data.group_ids))
    await ensure_groups_exist(ctx.store, group_ids)
    initial_password = generate_initial_password(min_length)
    new_user = NewUser(
        username=data.username,
        display_name=data.display_name,
        password_hash=await hash_password(initial_password),
        email=data.email,
        must_change_password=True,
        created_by=ctx.principal.user_id,
    )
    try:
        user = await ctx.store.create_user(new_user)
    except DuplicateError:
        raise conflict(USERNAME_TAKEN, "用户名已被使用") from None
    if group_ids:
        await ctx.store.set_user_groups(user.id, group_ids)
    summary = {"username": user.username, "group_ids": group_ids}
    await _record_user(ctx, "iam.user.create", user, summary)
    return UserCreatedOut(user=await user_out(ctx.store, user), initial_password=initial_password)


def _profile_patch(user: UserRecord, data: UserUpdateIn) -> UserPatch:
    patch: UserPatch = {}
    if data.display_name is not None and data.display_name != user.display_name:
        patch["display_name"] = data.display_name
    if "email" in data.model_fields_set and data.email != user.email:
        patch["email"] = data.email
    return patch


async def _group_change(
    ctx: AdminContext, user: UserRecord, data: UserUpdateIn
) -> tuple[frozenset[str], frozenset[str]] | None:
    """直属部门的（改前, 改后）；没传或没有变化时为 None。"""
    if data.group_ids is None:
        return None
    current = await ctx.store.list_user_group_ids(user.id)
    wanted = frozenset(data.group_ids)
    if wanted == current:
        return None
    if user.id == ctx.principal.user_id:
        # 防止借部门给自己提权：部门可能带有角色和资源授权，改自己的部门等于自己给自己授权
        error = self_forbidden("不能修改自己所在的部门")
        summary = {"field": "group_ids"}
        raise await deny(
            ctx, error, resource_type=USER_RESOURCE, resource_id=user.id, summary=summary
        )
    await ensure_groups_exist(ctx.store, wanted - current)
    return current, wanted


async def update_user(ctx: AdminContext, user_id: str, data: UserUpdateIn) -> UserOut:
    """可以改自己的姓名和邮箱，不能改自己的部门；所有检查都在写入之前。"""
    user = (await managed_user(ctx, user_id, allow_self=True)).user
    profile = _profile_patch(user, data)
    groups = await _group_change(ctx, user, data)
    before: dict[str, object] = {"display_name": user.display_name, "email": user.email}
    after: dict[str, object] = {**before, **profile}
    if profile:
        user = await _write_user(ctx.store, user_id, profile)
    if groups is not None:
        before["group_ids"], after["group_ids"] = groups
        await ctx.store.set_user_groups(user_id, groups[1])
    summary = changes(before, after)
    if summary["fields"]:
        await _record_user(ctx, "iam.user.update", user, summary)
    return await user_out(ctx.store, user)


# ---------------------------------------------------------------- 停用、启用、解锁、重置密码


async def _apply_status(
    ctx: AdminContext, user: UserRecord, action: str, patch: UserPatch
) -> UserRecord:
    """只在有变化时写库、记审计：重复点击「启用」「解锁」是空操作。"""
    summary = changes({key: getattr(user, key) for key in patch}, patch)
    if not summary["fields"]:
        return user
    updated = await _write_user(ctx.store, user.id, patch)
    await _record_user(ctx, action, updated, summary)
    return updated


async def disable_user(ctx: AdminContext, user_id: str) -> UserOut:
    """停用并清掉他的全部会话：手里的旧 Cookie 下一个请求即 401。已停用时是空操作。

    先改状态再清会话：UPDATE 持有这一行的锁直到提交，并发的登录在占名额时要等它提交，
    读到的是已停用；在这之前建好的会话随后一并清掉。
    """
    action = "iam.user.disable"
    managed = await managed_user(ctx, user_id)
    await _ensure_super_admin_remains(ctx, managed, action)
    patch: UserPatch = {"status": UserStatus.DISABLED}
    summary = changes({"status": managed.user.status}, patch)
    if not summary["fields"]:
        return await user_out(ctx.store, managed.user)
    user = await _write_user(ctx.store, user_id, patch)
    revoked = await ctx.sessions.revoke_user_sessions(user_id)
    await _record_user(ctx, action, user, {**summary, "revoked_sessions": revoked})
    return await user_out(ctx.store, user)


async def enable_user(ctx: AdminContext, user_id: str) -> UserOut:
    """启用同时清零失败次数和锁定时间。"""
    managed = await managed_user(ctx, user_id, allow_self=True)
    patch: UserPatch = {"status": UserStatus.ACTIVE, "failed_login_count": 0, "locked_until": None}
    user = await _apply_status(ctx, managed.user, "iam.user.enable", patch)
    return await user_out(ctx.store, user)


async def unlock_user(ctx: AdminContext, user_id: str) -> UserOut:
    managed = await managed_user(ctx, user_id, allow_self=True)
    patch: UserPatch = {"failed_login_count": 0, "locked_until": None}
    user = await _apply_status(ctx, managed.user, "iam.user.unlock", patch)
    return await user_out(ctx.store, user)


async def reset_password(ctx: AdminContext, user_id: str, *, min_length: int) -> InitialPasswordOut:
    """新初始密码、强制改密、解锁、清会话；审计只记「改了密码」，不记密码本身。"""
    user = (await managed_user(ctx, user_id)).user
    initial_password = generate_initial_password(min_length)
    now = datetime.now(UTC)
    patch: UserPatch = {
        "password_hash": await hash_password(initial_password),
        "must_change_password": True,
        "password_changed_at": now,
        "failed_login_count": 0,
        "locked_until": None,
    }
    await _write_user(ctx.store, user_id, patch)
    revoked = await ctx.sessions.revoke_user_sessions(user_id)
    # 动作名与 summary 的 revoked_sessions 与命令行重置（app.iam.bootstrap）一致
    summary = {
        "fields": ["password", "must_change_password"],
        "was_locked": user.is_locked(now),
        "revoked_sessions": revoked,
    }
    await _record_user(ctx, "iam.user.reset_password", user, summary)
    return InitialPasswordOut(initial_password=initial_password)


# ---------------------------------------------------------------- 删除与转移


async def count_owned_resources(
    resources: BoundResources, owner_id: str
) -> dict[ResourceType, int]:
    """每个已注册类型上他名下的资源数（各解析器共用请求会话，只能依次查询）。"""
    counts: dict[ResourceType, int] = {}
    for rtype, resolver in resources.items():
        counts[rtype] = await resolver.count_owned(owner_id)
    return counts


def _owned_detail(owned: Mapping[ResourceType, int]) -> str:
    parts = "、".join(f"{RESOURCE_TYPE_LABELS.get(t, t.value)} {n}" for t, n in owned.items() if n)
    return f"名下还有 {sum(owned.values())} 个资源（{parts}），需要转移给其他用户后才能删除"


async def _ensure_transfer_target(ctx: AdminContext, user: UserRecord, transfer_to: str) -> None:
    target = None if transfer_to == user.id else await ctx.store.get_user(transfer_to)
    if target is None or not target.is_active:
        # 错误码与标题和单个资源转移所有者（app.iam.grant_service）一致
        error = bad_request(
            INVALID_TRANSFER_TARGET, "转移对象无效", "转移对象必须是启用中的其他用户"
        )
        summary = {"transfer_to": transfer_to}
        raise await _rejected(ctx, error, "iam.user.delete", user, summary=summary)


async def _transfer_owned(
    store: IamStore,
    resources: BoundResources,
    owned: Mapping[ResourceType, int],
    *,
    owner_id: str,
    new_owner_id: str,
) -> dict[str, int]:
    """逐类转移名下资源，返回每类转了多少。

    新所有者在这些资源上原有的授权行（如曾被授予「编辑」）随后一次删掉：所有者身份已覆盖它们。
    """
    moved: list[tuple[ResourceType, str]] = []
    counts: dict[str, int] = {}
    for rtype, resolver in resources.items():
        if not owned.get(rtype):
            continue
        resource_ids = await resolver.transfer_all_owned(owner_id, new_owner_id)
        moved.extend((rtype, rid) for rid in resource_ids)
        counts[rtype.value] = len(resource_ids)
    await store.delete_subject_resource_grants(Subject(SubjectType.USER, new_owner_id), moved)
    return counts


async def _purge_user(store: IamStore, user_id: str) -> None:
    """移出全部部门 → 删角色绑定和资源授权 → 软删除（用户名随即可以复用）。"""
    subject = Subject(SubjectType.USER, user_id)
    await store.remove_user_from_all_groups(user_id)
    await store.delete_subject_bindings(subject)
    await store.delete_subject_grants(subject)
    await store.soft_delete_user(user_id, datetime.now(UTC))


async def delete_user(
    ctx: AdminContext, resources: BoundResources, user_id: str, *, transfer_to: str | None
) -> None:
    """按设计 2.6 的顺序在请求事务里完成：转移资源 → 移出部门 → 删绑定和授权 → 软删除 → 清会话。

    所有检查（层级、最后一个超级管理员、名下资源、转移对象）都在第一次写入之前。
    """
    managed = await managed_user(ctx, user_id)
    await _ensure_super_admin_remains(ctx, managed, "iam.user.delete")
    owned = await count_owned_resources(resources, user_id)
    if transfer_to is None and any(owned.values()):
        raise conflict(TRANSFER_REQUIRED, "名下还有资源，请先指定转移对象", _owned_detail(owned))
    transferred: dict[str, int] = {}
    if transfer_to is not None:
        await _ensure_transfer_target(ctx, managed.user, transfer_to)
        transferred = await _transfer_owned(
            ctx.store, resources, owned, owner_id=user_id, new_owner_id=transfer_to
        )
    await _purge_user(ctx.store, user_id)
    revoked = await ctx.sessions.revoke_user_sessions(user_id)
    summary = {
        "username": managed.user.username,
        "transfer_to": transfer_to,
        "transferred": transferred,
        "revoked_sessions": revoked,
    }
    await _record_user(ctx, "iam.user.delete", managed.user, summary)


# ---------------------------------------------------------------- 会话


async def user_sessions(ctx: AdminContext, user_id: str) -> list[SessionOut]:
    """查看会话也要过层级检查；可以看自己的。"""
    await managed_user(ctx, user_id, allow_self=True)
    records = await ctx.sessions.list_user_sessions(user_id)
    current = ctx.principal.session_id
    return [SessionOut.from_record(r, current_session_id=current) for r in records]


async def revoke_session(ctx: AdminContext, user_id: str, session_id: str) -> None:
    """revoke_session 不按用户限定：先确认会话属于这个用户，不属于按不存在处理。"""
    user = (await managed_user(ctx, user_id, allow_self=True)).user
    records = await ctx.sessions.list_user_sessions(user_id)
    if all(record.session_id != session_id for record in records):
        raise not_found(code=SESSION_NOT_FOUND, title="会话不存在或已失效")
    await ctx.sessions.revoke_session(session_id)
    summary = {"session_id": session_id[:SESSION_ID_AUDIT_CHARS]}
    await _record_user(ctx, "iam.session.revoke", user, summary)


async def revoke_all_sessions(ctx: AdminContext, user_id: str) -> None:
    """操作的是自己时保留当前会话，免得把自己也踢下线。"""
    user = (await managed_user(ctx, user_id, allow_self=True)).user
    keep = ctx.principal.session_id if user_id == ctx.principal.user_id else None
    revoked = await ctx.sessions.revoke_user_sessions(user_id, except_session_id=keep)
    summary = {"scope": "all", "revoked_sessions": revoked, "kept_current": keep is not None}
    await _record_user(ctx, "iam.session.revoke", user, summary)


# ---------------------------------------------------------------- 选人


def _quota(users: int, groups: int, limit: int) -> tuple[int, int]:
    """两类合计最多 limit 条：各自至少留一半名额，一类不够时让给另一类。"""
    take_groups = min(groups, max(limit // 2, limit - users))
    return min(users, limit - take_groups), take_groups


async def search_directory(
    store: IamStore, q: str, *, limit: int, kind: DirectoryType | None = None
) -> list[SubjectOut]:
    """启用中的用户（detail 为用户名）和部门（detail 为上级路径）；不含「全员」。

    kind 指定时只搜这一类，limit 全给它；不指定时两类分摊 limit。
    用户只按用户名和姓名匹配（store.search_users），不按邮箱：结果不含邮箱，
    按邮箱匹配会让只有 iam.directory.read 的人逐字符试出别人的邮箱。按邮箱找人走 GET /users。
    """
    users = await store.search_users(q, limit) if kind != DirectoryType.GROUP else []
    groups = await store.search_groups(q, limit) if kind != DirectoryType.USER else []
    user_count, group_count = _quota(len(users), len(groups), limit)
    paths = group_paths(await store.list_groups()) if group_count else {}
    return [
        *(user_subject_out(user) for user in users[:user_count]),
        *(group_subject_out(group, paths) for group in groups[:group_count]),
    ]
