"""资源授权服务（设计 2.4、5.5）：授权列表、设置与删除授权、转移所有者。

能不能授、能不能改删全部由 app.iam.authz 的纯函数判断，这里只负责取数、校验主体、写库和审计。
调用前资源守卫已确认资源存在、当前登录人有所需动作（grant / transfer）；
AuthorizedResource.granted 是他各主体的最高授权级别（不含所有者身份）。

写入都走请求级事务：存储、资源解析器、审计 record 用的是同一个数据库会话，一起提交或回滚。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import Request

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditSink, record_rejection
from app.core.errors import AppError
from app.iam.authz import can_remove_grant, can_set_grant, grantable_levels
from app.iam.deps import record_denial
from app.iam.errors import bad_request, forbidden, not_found
from app.iam.permissions import (
    EVERYONE_SUBJECT_ID,
    OWNERLESS_RESOURCE_TYPES,
    Level,
    Subject,
    SubjectType,
)
from app.iam.ports import GrantRecord, IamStore
from app.iam.principal import Principal
from app.iam.resource_deps import AuthorizedResource
from app.iam.resources import ResourceRef, ResourceResolver
from app.iam.schemas.common import SubjectOut, UserBrief
from app.iam.schemas.grants import GrantIn, GrantListOut, GrantOut, GrantResourceOut
from app.iam.subjects import (
    describe_subjects,
    describe_users,
    everyone_subject_out,
    group_paths,
    group_subject_out,
    user_subject_out,
)

GRANT_EVERYONE_PERMISSION = "iam.grant.everyone"

LEVEL_NOT_GRANTABLE = "LEVEL_NOT_GRANTABLE"
GRANT_TO_OWNER = "GRANT_TO_OWNER"
SUBJECT_NOT_FOUND = "SUBJECT_NOT_FOUND"
GRANT_NOT_FOUND = "GRANT_NOT_FOUND"
INVALID_TRANSFER_TARGET = "INVALID_TRANSFER_TARGET"
PERMISSION_DENIED = "PERMISSION_DENIED"

AUDIT_CATEGORY = "iam"
ACTION_SET = "iam.grant.set"
ACTION_REMOVE = "iam.grant.remove"
ACTION_TRANSFER = "iam.resource.transfer"

# 原所有者转移后保留的级别
FORMER_OWNER_LEVEL = Level.MANAGE
# 列表排序：全员在前，然后部门、用户，各自按名称
SUBJECT_TYPE_ORDER = (SubjectType.EVERYONE, SubjectType.GROUP, SubjectType.USER)


@dataclass(frozen=True, slots=True)
class GrantContext:
    """一次授权请求的公共依赖。request 给拒绝审计取路由，审计 record 与存储同一个事务。"""

    request: Request
    principal: Principal
    store: IamStore
    audit: AuditSink


# ---------------------------------------------------------------- 列表


async def list_grants(ctx: GrantContext, resource: AuthorizedResource) -> GrantListOut:
    """授权列表与当前登录人在这个资源上的能力（my_actions、可授级别、每行能否改删）。"""
    ref = resource.ref
    grants = await ctx.store.list_resource_grants(ref.resource_type, ref.resource_id)
    subjects = await describe_subjects(ctx.store, [grant.subject for grant in grants])
    owner_id = resource_owner_id(ref)
    user_ids = [grant.granted_by for grant in grants if grant.granted_by]
    users = await describe_users(ctx.store, [*user_ids, owner_id] if owner_id else user_ids)
    items = [
        _grant_out(
            grant,
            subject=subjects[grant.subject],
            granted_by=users.get(grant.granted_by) if grant.granted_by else None,
            flags=_row_flags(ctx.principal, ref, resource.granted, grant),
        )
        for grant in grants
    ]
    levels = grantable_levels(ctx.principal, ref, resource.granted)
    return GrantListOut(
        resource=GrantResourceOut(
            resource_type=ref.resource_type, resource_id=ref.resource_id, name=ref.name
        ),
        owner=users.get(owner_id) if owner_id else None,
        my_actions=sorted(resource.actions),
        grantable_levels=list(levels),
        can_grant_everyone=bool(levels) and ctx.principal.has(GRANT_EVERYONE_PERMISSION),
        items=sorted(items, key=_display_order),
    )


def _display_order(item: GrantOut) -> tuple[int, str, str]:
    subject = item.subject
    return SUBJECT_TYPE_ORDER.index(subject.subject_type), subject.name, subject.subject_id


def _row_flags(
    principal: Principal, ref: ResourceRef, granted: Level | None, grant: GrantRecord
) -> tuple[bool, bool]:
    """(editable, removable)。

    editable：存在一个不同于当前级别、can_set_grant 为真的可授级别；
    另外按设计 2.4 排除提交了也会被拒的行（全员行需要 iam.grant.everyone、所有者本人的行）。
    """
    removable = can_remove_grant(principal, ref, granted, existing=grant)
    if not _subject_settable(principal, ref, grant.subject):
        return False, removable
    editable = any(
        level != grant.level
        and can_set_grant(principal, ref, granted, existing=grant, new_level=level)
        for level in grantable_levels(principal, ref, granted)
    )
    return editable, removable


def _subject_settable(principal: Principal, ref: ResourceRef, subject: Subject) -> bool:
    """set_grant 主体规则里不用查库的部分：全员要有权限，不能是所有者本人。"""
    if subject.type == SubjectType.EVERYONE:
        return principal.has(GRANT_EVERYONE_PERMISSION)
    return not _is_owner_subject(ref, subject)


# ---------------------------------------------------------------- 设置与删除


async def set_grant(ctx: GrantContext, resource: AuthorizedResource, data: GrantIn) -> GrantOut:
    """新增或修改一个主体的授权，返回写入后的这一行。"""
    ref, principal = resource.ref, ctx.principal
    subject = Subject(SubjectType(data.subject_type), data.subject_id)
    level = Level(data.level)
    summary = _subject_summary(principal, subject) | {"level": int(level)}
    if level not in grantable_levels(principal, ref, resource.granted):
        await _deny(ctx, ref, LEVEL_NOT_GRANTABLE, summary)
        raise forbidden(code=LEVEL_NOT_GRANTABLE, title="不能授予这个级别")
    described = await _target_subject(ctx, ref, subject)
    existing = await ctx.store.get_resource_grant(ref.resource_type, ref.resource_id, subject)
    summary["previous_level"] = int(existing.level) if existing is not None else None
    if not can_set_grant(principal, ref, resource.granted, existing=existing, new_level=level):
        await _deny(ctx, ref, PERMISSION_DENIED, summary)
        raise forbidden(title="不能修改这条授权")
    stored = await ctx.store.upsert_resource_grant(
        GrantRecord(
            resource_type=ref.resource_type,
            resource_id=ref.resource_id,
            subject=subject,
            level=level,
            granted_by=principal.user_id,
            granted_at=datetime.now(tz=UTC),
        )
    )
    await ctx.audit.record(_event(ctx, ref, action=ACTION_SET, summary=summary))
    granted = await _granted_after_change(ctx, resource, subject)
    return _grant_out(
        stored,
        subject=described,
        granted_by=_principal_brief(principal),
        flags=_row_flags(principal, ref, granted, stored),
    )


async def remove_grant(ctx: GrantContext, resource: AuthorizedResource, subject: Subject) -> None:
    ref = resource.ref
    existing = await ctx.store.get_resource_grant(ref.resource_type, ref.resource_id, subject)
    if existing is None:
        raise not_found(code=GRANT_NOT_FOUND, title="授权不存在")
    summary = _subject_summary(ctx.principal, existing.subject) | {"level": int(existing.level)}
    if not can_remove_grant(ctx.principal, ref, resource.granted, existing=existing):
        await _deny(ctx, ref, PERMISSION_DENIED, summary)
        raise forbidden(title="不能删除这条授权")
    await ctx.store.delete_resource_grant(ref.resource_type, ref.resource_id, existing.subject)
    await ctx.audit.record(_event(ctx, ref, action=ACTION_REMOVE, summary=summary))


async def _target_subject(ctx: GrantContext, ref: ResourceRef, subject: Subject) -> SubjectOut:
    """校验授权对象并返回它的展示信息。

    全员：id 必须是 '*'（否则 404），且要有 iam.grant.everyone（否则 403）；
    用户：存在、未删除、启用中（否则 404），且不是所有者本人（否则 400）；部门：存在（否则 404）。
    """
    if subject.type == SubjectType.EVERYONE:
        if subject.id != EVERYONE_SUBJECT_ID:
            raise _subject_not_found()
        if not ctx.principal.has(GRANT_EVERYONE_PERMISSION):
            await _deny(ctx, ref, PERMISSION_DENIED, {"permission": GRANT_EVERYONE_PERMISSION})
            raise forbidden(title="没有权限授权给全员")
        return everyone_subject_out()
    if subject.type == SubjectType.GROUP:
        groups = await ctx.store.list_groups()
        group = next((g for g in groups if g.id == subject.id), None)
        if group is None:
            raise _subject_not_found()
        return group_subject_out(group, group_paths(groups))
    user = await ctx.store.get_user(subject.id)
    if user is None or not user.is_active:
        raise _subject_not_found()
    if _is_owner_subject(ref, subject):
        raise bad_request(GRANT_TO_OWNER, "不能授权给所有者本人")
    return user_subject_out(user)


async def _granted_after_change(
    ctx: GrantContext, resource: AuthorizedResource, subject: Subject
) -> Level | None:
    """改的是自己所在主体（本人、所在部门、全员）的行时重新取级别：返回的 editable 按改后的算。"""
    subjects = ctx.principal.subjects()
    if subject not in subjects:
        return resource.granted
    ref = resource.ref
    levels = await ctx.store.list_max_grant_levels(ref.resource_type, [ref.resource_id], subjects)
    return levels.get(ref.resource_id)


# ---------------------------------------------------------------- 转移所有者


async def transfer_resource(
    ctx: GrantContext,
    resource: AuthorizedResource,
    resolver: ResourceResolver,
    new_owner_id: str,
) -> None:
    """改所有者；原所有者保留「管理」级授权（授权人记操作人），新所有者原有的授权行删除。

    转移对象无效时 400，并记一条 iam.resource.transfer 的失败审计（独立事务）。
    """
    ref = resource.ref
    old_owner_id = resource_owner_id(ref)
    summary = {"old_owner_id": old_owner_id, "new_owner_id": new_owner_id}
    target = await ctx.store.get_user(new_owner_id)
    if target is None or not target.is_active or new_owner_id == old_owner_id:
        error = bad_request(
            INVALID_TRANSFER_TARGET,
            "转移对象无效",
            "新所有者必须是启用中的用户，且不是当前所有者",
        )
        event = _event(ctx, ref, action=ACTION_TRANSFER, summary=summary)
        await record_rejection(ctx.audit, event, error_code=error.code)
        raise error
    await resolver.transfer_owner(ref.resource_id, new_owner_id)
    if old_owner_id is not None:
        await ctx.store.upsert_resource_grant(
            GrantRecord(
                resource_type=ref.resource_type,
                resource_id=ref.resource_id,
                subject=Subject(SubjectType.USER, old_owner_id),
                level=FORMER_OWNER_LEVEL,
                granted_by=ctx.principal.user_id,
                granted_at=datetime.now(tz=UTC),
            )
        )
    await ctx.store.delete_resource_grant(
        ref.resource_type, ref.resource_id, Subject(SubjectType.USER, new_owner_id)
    )
    await ctx.audit.record(_event(ctx, ref, action=ACTION_TRANSFER, summary=summary))


# ---------------------------------------------------------------- 公共


def resource_owner_id(ref: ResourceRef) -> str | None:
    """资源的所有者；无所有者的类型即使带了 owner_id 也不算（与 authz.is_owner 一致）。"""
    if ref.resource_type in OWNERLESS_RESOURCE_TYPES:
        return None
    return ref.owner_id


def _is_owner_subject(ref: ResourceRef, subject: Subject) -> bool:
    owner_id = resource_owner_id(ref)
    return owner_id is not None and subject == Subject(SubjectType.USER, owner_id)


def _subject_not_found() -> AppError:
    return not_found(code=SUBJECT_NOT_FOUND, title="授权对象不存在")


def _subject_summary(principal: Principal, subject: Subject) -> dict[str, Any]:
    """审计摘要里的主体；授给自己时加 self（管理员要看内容得先给自己授权，这一条要醒目）。"""
    summary: dict[str, Any] = {
        "subject_type": SubjectType(subject.type).value,
        "subject_id": subject.id,
    }
    if subject == Subject(SubjectType.USER, principal.user_id):
        summary["self"] = True
    return summary


def _principal_brief(principal: Principal) -> UserBrief:
    return UserBrief(
        id=principal.user_id, username=principal.username, display_name=principal.display_name
    )


def _grant_out(
    grant: GrantRecord,
    *,
    subject: SubjectOut,
    granted_by: UserBrief | None,
    flags: tuple[bool, bool],
) -> GrantOut:
    editable, removable = flags
    return GrantOut(
        subject=subject,
        level=grant.level,
        granted_by=granted_by,
        granted_at=grant.granted_at,
        editable=editable,
        removable=removable,
    )


def _event(
    ctx: GrantContext, ref: ResourceRef, *, action: str, summary: Mapping[str, Any]
) -> AuditEvent:
    """授权操作的审计事件，资源列写资源自己的类型和 id；成功时与业务写入同事务记录。"""
    principal = ctx.principal
    return AuditEvent(
        action=action,
        category=AUDIT_CATEGORY,
        resource_type=ref.resource_type.value,
        resource_id=ref.resource_id,
        resource_name=ref.name,
        summary=dict(summary),
        actor=AuditActor(
            actor_id=principal.user_id,
            actor_type=ActorType.USER,
            actor_name=principal.display_name,
            ip=principal.client_ip,
            user_agent=principal.user_agent,
        ),
    )


async def _deny(
    ctx: GrantContext, ref: ResourceRef, error_code: str, summary: Mapping[str, Any]
) -> None:
    """规则拒绝（403）记一条 authz.denied，资源列写这个资源，按资源筛审计才查得到。"""
    await record_denial(
        ctx.request,
        ctx.audit,
        ctx.principal,
        error_code=error_code,
        summary=summary,
        resource_type=ref.resource_type.value,
        resource_id=ref.resource_id,
        resource_name=ref.name,
    )
