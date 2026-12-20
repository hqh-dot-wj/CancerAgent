"""命令行账号操作（设计 3.7）：建超级管理员、重置密码。写成纯业务函数，cli.py 只做装配和提交。

- 初始密码只通过返回值交给调用方（命令行打印一次），不进日志、不进审计。
- 审计操作人是 system：命令行没有登录人。
- 不提交事务：调用方确认全部成功后再提交；会话吊销在 Redis 里立即生效。
- 系统角色由迁移写入；这里不补种子角色（会把管理员删掉的默认角色加回去），缺了直接报错。
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditSink
from app.iam.auth_service import USER_RESOURCE
from app.iam.passwords import generate_initial_password, hash_password
from app.iam.permissions import SUPER_ADMIN_ROLE_ID, Subject, SubjectType
from app.iam.ports import (
    BindingRecord,
    DuplicateError,
    IamStore,
    NewUser,
    SessionStore,
    UserRecord,
)
from app.iam.schemas.names import normalize_name
from app.iam.usernames import USERNAME_RULE, is_username, normalize_username

DISPLAY_NAME_MAX_LENGTH = 128
IAM_CATEGORY = "iam"
BOOTSTRAP_ACTION = "iam.bootstrap.super_admin"
RESET_ACTION = "iam.user.reset_password"
SYSTEM_ACTOR = AuditActor(actor_id=None, actor_type=ActorType.SYSTEM, actor_name="命令行")


class BootstrapError(Exception):
    """可以直接展示给命令行操作者的业务错误。"""


async def create_super_admin(
    store: IamStore,
    audit: AuditSink,
    *,
    username: str,
    display_name: str | None,
    min_length: int,
) -> tuple[UserRecord, str]:
    """建一个强制改密、绑定超级管理员角色的账号，返回（用户, 初始密码）。用户名已存在时拒绝。"""
    name = _valid_username(username)
    shown = _valid_display_name(display_name, default=name)
    if await store.get_role(SUPER_ADMIN_ROLE_ID) is None:
        raise BootstrapError("超级管理员角色不存在，请先执行数据库迁移（alembic upgrade head）")
    if await store.get_user_by_username(name) is not None:
        raise BootstrapError(f"用户名已存在：{name}")
    initial = generate_initial_password(min_length)
    try:
        user = await store.create_user(
            NewUser(
                username=name,
                display_name=shown,
                password_hash=await hash_password(initial),
                must_change_password=True,
            )
        )
    except DuplicateError as exc:  # 与并发建号撞上
        raise BootstrapError(f"用户名已存在：{name}") from exc
    await store.add_role_binding(
        BindingRecord(
            role_id=SUPER_ADMIN_ROLE_ID,
            subject=Subject(SubjectType.USER, user.id),
            granted_by=None,
            granted_at=datetime.now(UTC),
        )
    )
    await audit.record(_system_event(BOOTSTRAP_ACTION, user, {"username": user.username}))
    return user, initial


async def reset_password(
    store: IamStore,
    sessions: SessionStore,
    audit: AuditSink,
    *,
    username: str,
    min_length: int,
) -> tuple[UserRecord, str]:
    """换一个新初始密码：强制改密、清零失败次数并解锁、吊销全部会话。返回（用户, 初始密码）。"""
    name = normalize_username(username)
    user = await store.get_user_by_username(name)
    if user is None:
        raise BootstrapError(f"用户不存在：{name}")
    initial = generate_initial_password(min_length)
    updated = await store.update_user(
        user.id,
        {
            "password_hash": await hash_password(initial),
            "must_change_password": True,
            "password_changed_at": datetime.now(UTC),
            "failed_login_count": 0,
            "locked_until": None,
        },
    )
    if updated is None:  # 与并发删除撞上
        raise BootstrapError(f"用户不存在：{name}")
    revoked = await sessions.revoke_user_sessions(user.id)
    await audit.record(_system_event(RESET_ACTION, updated, {"revoked_sessions": revoked}))
    return updated, initial


def _valid_username(raw: str) -> str:
    name = normalize_username(raw)
    if not is_username(name):
        raise BootstrapError(USERNAME_RULE)
    return name


def _valid_display_name(raw: str | None, *, default: str) -> str:
    """与接口建号同一套名称规则（app.iam.schemas.names）；规范化后为空时用用户名。"""
    try:
        shown = normalize_name(raw or "") or default
    except ValueError as exc:
        raise BootstrapError(f"显示名{exc}") from None
    if len(shown) > DISPLAY_NAME_MAX_LENGTH:
        raise BootstrapError(f"显示名不能超过 {DISPLAY_NAME_MAX_LENGTH} 个字符")
    return shown


def _system_event(action: str, user: UserRecord, summary: dict[str, object]) -> AuditEvent:
    return AuditEvent(
        action=action,
        category=IAM_CATEGORY,
        resource_type=USER_RESOURCE,
        resource_id=user.id,
        resource_name=user.display_name,
        summary=summary,
        actor=SYSTEM_ACTOR,
    )
