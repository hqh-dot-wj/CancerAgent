"""部门与成员管理（设计 2.7、5.3），以及用户、部门两个服务共用的后台管理上下文与审计辅助。

公共部分放在这里而不是用户服务：用户服务要校验请求里的部门，本来就依赖这一层。

- 同级重名、移动成环、有下级或成员时删除，都在写入之前检查，分别 409；
  存储只兜底外键类错误，不能靠它报这些业务错误；
- 移动部门先锁部门树再读子树：并发移动排队，成环按前一个提交后的树判断；
- 删除部门时同一事务删掉它的角色绑定和资源授权（主体 id 没有外键，由这里清理）；
- 不能调整自己的部门：部门可能带有角色和资源授权，把自己加入、移出部门，或移动自己所在的部门
  （整棵子树改继承新上级的授权），都等于自己给自己授权；超级管理员移动部门不受这条限制；
- 加入、移出部门的人权限不能高于操作人（层级规则同编辑用户）；
- 存储对不存在的部门、用户静默跳过，所以请求里引用的 id 都先校验：部门 404，用户 400。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import Depends, Request

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditSink, record_rejection
from app.core.errors import AppError
from app.core.pagination import CursorPage, CursorPayload, decode_cursor, encode_cursor
from app.iam.accounts import SELF_MODIFICATION_FORBIDDEN, USER_NOT_FOUND, ensure_manageable
from app.iam.deps import AuditSinkDep, IamStoreDep, PrincipalDep, SessionStoreDep, record_denial
from app.iam.errors import bad_request, conflict, forbidden, groups_not_found
from app.iam.permissions import Subject, SubjectType
from app.iam.ports import (
    DuplicateError,
    GroupPatch,
    GroupRecord,
    IamStore,
    NewGroup,
    Page,
    PageRequest,
    SessionStore,
    UserRecord,
)
from app.iam.principal import Principal
from app.iam.schemas.groups import GroupCreateIn, GroupOut, GroupUpdateIn, MemberOut

IAM_CATEGORY = "iam"
GROUP_RESOURCE = "group"
GROUP_NAME_TAKEN = "GROUP_NAME_TAKEN"
GROUP_CYCLE = "GROUP_CYCLE"
GROUP_NOT_EMPTY = "GROUP_NOT_EMPTY"
MEMBER_NOT_FOUND = "MEMBER_NOT_FOUND"


# ---------------------------------------------------------------- 后台管理公共部分


@dataclass(frozen=True, slots=True)
class AdminContext:
    """一次后台管理请求：操作人，以及本请求的存储、审计、会话。request 只给拒绝审计取方法和路由。"""

    request: Request
    principal: Principal
    store: IamStore
    audit: AuditSink
    sessions: SessionStore


async def admin_context(
    *,
    request: Request,
    principal: PrincipalDep,
    store: IamStoreDep,
    audit: AuditSinkDep,
    sessions: SessionStoreDep,
) -> AdminContext:
    """只做装配：权限码由路由 dependencies 里的守卫先校验（同一请求内 principal 有缓存）。"""
    return AdminContext(
        request=request, principal=principal, store=store, audit=audit, sessions=sessions
    )


AdminContextDep = Annotated[AdminContext, Depends(admin_context)]


def _admin_event(
    ctx: AdminContext,
    action: str,
    *,
    resource_type: str,
    resource_id: str,
    resource_name: str | None,
    summary: Mapping[str, Any],
) -> AuditEvent:
    principal = ctx.principal
    actor = AuditActor(
        actor_id=principal.user_id,
        actor_type=ActorType.USER,
        actor_name=principal.display_name,
        ip=principal.client_ip,
        user_agent=principal.user_agent,
    )
    return AuditEvent(
        action=action,
        category=IAM_CATEGORY,
        resource_type=resource_type,
        resource_id=resource_id,
        resource_name=resource_name,
        summary=dict(summary),
        actor=actor,
    )


async def record_event(
    ctx: AdminContext,
    action: str,
    *,
    resource_type: str,
    resource_id: str,
    resource_name: str | None,
    summary: Mapping[str, Any],
) -> None:
    """成功的管理操作：与业务写入同事务，事务回滚时一起回滚。"""
    event = _admin_event(
        ctx,
        action,
        resource_type=resource_type,
        resource_id=resource_id,
        resource_name=resource_name,
        summary=summary,
    )
    await ctx.audit.record(event)


async def deny(
    ctx: AdminContext,
    error: AppError,
    *,
    resource_type: str,
    resource_id: str,
    summary: Mapping[str, Any] | None = None,
) -> AppError:
    """业务规则拒绝：记一条 authz.denied（独立事务），返回原错误由调用方抛出。"""
    await record_denial(
        ctx.request,
        ctx.audit,
        ctx.principal,
        error_code=error.code,
        summary=summary,
        resource_type=resource_type,
        resource_id=resource_id,
    )
    return error


async def reject(
    ctx: AdminContext,
    error: AppError,
    *,
    action: str,
    resource_type: str,
    resource_id: str,
    resource_name: str | None = None,
    summary: Mapping[str, Any] | None = None,
) -> AppError:
    """安全相关的 409 / 400 拒绝（如 LAST_SUPER_ADMIN）：记一条 action 的失败审计，返回原错误。

    独立事务写入（app.core.audit.record_rejection），请求随后回滚也不丢；403 类拒绝用 deny。
    """
    event = _admin_event(
        ctx,
        action,
        resource_type=resource_type,
        resource_id=resource_id,
        resource_name=resource_name,
        summary=summary or {},
    )
    await record_rejection(ctx.audit, event, error_code=error.code)
    return error


def self_forbidden(title: str) -> AppError:
    return forbidden(code=SELF_MODIFICATION_FORBIDDEN, title=title)


def audit_value(value: object) -> object:
    """摘要里的值统一成 JSON 原生类型（审计表的 summary 是 JSONB）。"""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, frozenset | set):
        return sorted(value)
    return value


def changes(before: Mapping[str, object], after: Mapping[str, object]) -> dict[str, Any]:
    """审计摘要：改了哪些字段及前后值。调用方只传非敏感字段。"""
    fields = sorted(k for k in after if audit_value(before.get(k)) != audit_value(after[k]))
    return {
        "fields": fields,
        "before": {k: audit_value(before.get(k)) for k in fields},
        "after": {k: audit_value(after[k]) for k in fields},
    }


def page_after(cursor: str | None) -> CursorPayload | None:
    """游标解不开 → 400 INVALID_CURSOR；排序键不是时间时存储层报同样的错。"""
    return decode_cursor(cursor) if cursor else None


def next_cursor(page: Page[UserRecord]) -> str | None:
    """用户列表与部门成员都按 created_at 倒序、id 倒序翻页。"""
    if not page.has_more or not page.items:
        return None
    last = page.items[-1]
    return encode_cursor(CursorPayload(sort_value=last.created_at.isoformat(), id=last.id))


async def ensure_groups_exist(store: IamStore, group_ids: Collection[str]) -> None:
    if not group_ids:
        return
    groups = await store.list_groups_by_ids(group_ids)
    missing = set(group_ids) - {group.id for group in groups}
    if missing:
        raise groups_not_found(missing)


# ---------------------------------------------------------------- 部门


def name_taken() -> AppError:
    return conflict(GROUP_NAME_TAKEN, "同一上级下已有同名部门")


def _found(group: GroupRecord | None) -> GroupRecord:
    """检查通过后、写入之前部门被并发删除时按不存在处理。"""
    if group is None:
        raise groups_not_found()
    return group


async def _member_count(store: IamStore, group_id: str) -> int:
    return (await store.count_members_by_group()).get(group_id, 0)


async def _record_group(
    ctx: AdminContext, action: str, group: GroupRecord, summary: Mapping[str, Any]
) -> None:
    await record_event(
        ctx,
        action,
        resource_type=GROUP_RESOURCE,
        resource_id=group.id,
        resource_name=group.name,
        summary=summary,
    )


async def list_groups(store: IamStore) -> list[GroupOut]:
    """全量返回，前端建树；直属成员数一次 GROUP BY 取回。"""
    groups = await store.list_groups()
    counts = await store.count_members_by_group()
    return [GroupOut.from_record(g, member_count=counts.get(g.id, 0)) for g in groups]


async def create_group(ctx: AdminContext, data: GroupCreateIn) -> GroupOut:
    if data.parent_id is not None:
        await ensure_groups_exist(ctx.store, [data.parent_id])
    new_group = NewGroup(name=data.name, parent_id=data.parent_id, sort_order=data.sort_order)
    try:
        group = await ctx.store.create_group(new_group)
    except DuplicateError:
        raise name_taken() from None
    summary = {"name": group.name, "parent_id": group.parent_id, "sort_order": group.sort_order}
    await _record_group(ctx, "iam.group.create", group, summary)
    return GroupOut.from_record(group, member_count=0)


def _group_patch(group: GroupRecord, data: GroupUpdateIn) -> GroupPatch:
    patch: GroupPatch = {}
    if data.name is not None and data.name != group.name:
        patch["name"] = data.name
    if data.sort_order is not None and data.sort_order != group.sort_order:
        patch["sort_order"] = data.sort_order
    return patch


async def _ensure_not_moving_self(
    ctx: AdminContext, group: GroupRecord, target: str | None, subtree: frozenset[str]
) -> None:
    """不能移动自己所在的部门或它的上级：整棵子树（含他自己）会改继承新上级的角色和资源授权。

    超级管理员本来就有全部权限，移动不会给他带来新权限，不受这条限制。
    """
    if ctx.principal.is_super_admin:
        return
    own = subtree & await ctx.store.list_user_group_ids(ctx.principal.user_id)
    if not own:
        return
    error = self_forbidden("不能移动自己所在的部门")
    summary = {"parent_id": target, "own_group_ids": sorted(own)}
    raise await deny(
        ctx, error, resource_type=GROUP_RESOURCE, resource_id=group.id, summary=summary
    )


async def _checked_move(
    ctx: AdminContext, group: GroupRecord, data: GroupUpdateIn, subtree: frozenset[str]
) -> tuple[bool, str | None]:
    """（是否移动, 新上级）。parent_id 显式传 null 表示移到顶层，不传或与现在相同表示不动。

    subtree 是锁住部门树之后读到的整棵子树（含自身）：成环与「移动自己所在的部门」都按它判断。
    """
    if "parent_id" not in data.model_fields_set or data.parent_id == group.parent_id:
        return False, group.parent_id
    target = data.parent_id
    if target is not None:
        await ensure_groups_exist(ctx.store, [target])
    await _ensure_not_moving_self(ctx, group, target, subtree)
    # 下级集合含自身：移到自己下面同样成环
    if target is not None and target in subtree:
        raise conflict(GROUP_CYCLE, "不能把部门移到它自己或它的下级部门下面")
    return True, target


async def _record_move(
    ctx: AdminContext, before: GroupRecord, after: GroupRecord, new_parent: str | None
) -> None:
    """摘要带上整棵子树的成员数（去重、不含已删除用户）：这些人继承的授权都随之改变。"""
    members = await ctx.store.list_group_members(
        before.id, include_descendants=True, q=None, page=PageRequest(limit=1)
    )
    summary = changes({"parent_id": before.parent_id}, {"parent_id": new_parent})
    summary["affected_members"] = members.total
    if members.total_capped:
        summary["affected_members_capped"] = True
    await _record_group(ctx, "iam.group.move", after, summary)


async def update_group(ctx: AdminContext, group_id: str, data: GroupUpdateIn) -> GroupOut:
    """先改名再移动：带着新名字移过去，新上级下恰好有旧名字时不会误报重名。

    请求带 parent_id 时先锁部门树，再读部门和它的子树：并发移动排队，后一个按前一个提交后的树
    判断成环（409），不会撞上闭包表主键冲突。
    """
    subtree = frozenset[str]()
    if "parent_id" in data.model_fields_set:
        subtree = await ctx.store.list_descendant_group_ids(group_id, for_update=True)
    group = _found(await ctx.store.get_group(group_id))
    moving, new_parent = await _checked_move(ctx, group, data, subtree)
    patch = _group_patch(group, data)
    updated = group
    try:
        if patch:
            updated = _found(await ctx.store.update_group(group_id, patch))
        if moving:
            updated = _found(await ctx.store.move_group(group_id, new_parent))
    except DuplicateError:
        raise name_taken() from None
    if patch:
        before = {"name": group.name, "sort_order": group.sort_order}
        await _record_group(ctx, "iam.group.update", updated, changes(before, patch))
    if moving:
        await _record_move(ctx, group, updated, new_parent)
    member_count = await _member_count(ctx.store, group_id)
    return GroupOut.from_record(updated, member_count=member_count)


async def delete_group(ctx: AdminContext, group_id: str) -> None:
    """有下级部门或成员时拒绝；删除前同一事务清掉授给它的角色和资源权限。"""
    group = _found(await ctx.store.get_group(group_id))
    members = await _member_count(ctx.store, group_id)
    children = await ctx.store.count_child_groups(group_id)
    if members or children:
        detail = f"下级部门 {children} 个，直属成员 {members} 人"
        raise conflict(GROUP_NOT_EMPTY, "部门下还有下级部门或成员，不能删除", detail)
    subject = Subject(SubjectType.GROUP, group_id)
    bindings = await ctx.store.delete_subject_bindings(subject)
    grants = await ctx.store.delete_subject_grants(subject)
    await ctx.store.delete_group(group_id)
    summary = {
        "name": group.name,
        "parent_id": group.parent_id,
        "role_bindings": bindings,
        "grants": grants,
    }
    await _record_group(ctx, "iam.group.delete", group, summary)


# ---------------------------------------------------------------- 成员


async def group_members(
    store: IamStore,
    group_id: str,
    *,
    include_descendants: bool,
    q: str | None,
    cursor: str | None,
    limit: int,
) -> CursorPage[MemberOut]:
    _found(await store.get_group(group_id))
    page = await store.list_group_members(
        group_id,
        include_descendants=include_descendants,
        q=q,
        page=PageRequest(limit=limit, after=page_after(cursor)),
    )
    return CursorPage[MemberOut](
        items=[MemberOut.model_validate(user) for user in page.items],
        next_cursor=next_cursor(page),
        has_more=page.has_more,
        total=page.total,
        total_capped=page.total_capped,
    )


async def _deny_self_membership(ctx: AdminContext, group: GroupRecord) -> AppError:
    # 防止借部门给自己提权：部门可能带有角色和资源授权，自己的部门只能由别人调整
    error = self_forbidden("不能把自己加入或移出部门")
    summary = {"user_id": ctx.principal.user_id}
    return await deny(
        ctx, error, resource_type=GROUP_RESOURCE, resource_id=group.id, summary=summary
    )


async def _ensure_manageable(
    ctx: AdminContext, group: GroupRecord, user_ids: Sequence[str]
) -> None:
    """加入、移出部门会改变他继承的角色和授权：有人权限高于操作人时整批 403，并记拒绝审计。"""
    try:
        await ensure_manageable(ctx.store, ctx.principal, user_ids)
    except AppError as exc:
        summary = {"user_ids": list(user_ids)}
        await deny(ctx, exc, resource_type=GROUP_RESOURCE, resource_id=group.id, summary=summary)
        raise


async def add_members(ctx: AdminContext, group_id: str, user_ids: Sequence[str]) -> None:
    """已在部门里的忽略；有不存在或已删除的用户（400，detail 列出 id）、有权限比自己高的人
    （403）时整批拒绝。"""
    group = _found(await ctx.store.get_group(group_id))
    ids = list(dict.fromkeys(user_ids))
    if ctx.principal.user_id in ids:
        raise await _deny_self_membership(ctx, group)
    users = await ctx.store.list_users_by_ids(ids)
    found = {user.id for user in users}
    missing = [user_id for user_id in ids if user_id not in found]
    if missing:
        detail = f"不存在或已删除的用户：{'、'.join(missing)}"
        raise bad_request(USER_NOT_FOUND, "用户不存在", detail)
    await _ensure_manageable(ctx, group, ids)
    added = await ctx.store.add_group_members(group_id, ids)
    await _record_group(ctx, "iam.group.member.add", group, {"user_ids": ids, "added": added})


async def remove_member(ctx: AdminContext, group_id: str, user_id: str) -> None:
    group = _found(await ctx.store.get_group(group_id))
    if user_id == ctx.principal.user_id:
        raise await _deny_self_membership(ctx, group)
    await _ensure_manageable(ctx, group, [user_id])
    if not await ctx.store.remove_group_member(group_id, user_id):
        raise AppError(
            status_code=HTTPStatus.NOT_FOUND,
            code=MEMBER_NOT_FOUND,
            title="该用户不是这个部门的直属成员",
        )
    await _record_group(ctx, "iam.group.member.remove", group, {"user_id": user_id})
