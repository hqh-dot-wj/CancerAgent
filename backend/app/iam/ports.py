"""IAM 持久化端口：记录类型与存储协议。

- SQL 实现：app.iam.repo.SqlAlchemyIamStore（每个请求一个 AsyncSession，不在内部提交）。
- 测试替身：tests/helpers/iam_memory_store.InMemoryIamStore（与 SQL 实现跑同一套契约测试）。

约定：
- 用户名进入存储前已归一化（去首尾空白、转小写）。
- 读方法（get_/list_/count_/search_ 开头）不写库；写方法在内部 flush，让唯一约束冲突在请求内暴露，
  冲突统一抛 DuplicateError。
- 已软删除的用户只在 list_users_by_ids(include_deleted=True) 中返回（用于显示历史操作人）。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, TypedDict

from app.core.pagination import CursorPayload
from app.iam.permissions import Level, ResourceType, Subject


class UserStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class DuplicateError(Exception):
    """唯一约束冲突（用户名、同级部门名、角色名）。"""

    def __init__(self, field: str) -> None:
        super().__init__(f"duplicate {field}")
        self.field = field


@dataclass(frozen=True, slots=True)
class PageRequest:
    """游标分页请求；after 为上一页最后一条的排序键。"""

    limit: int
    after: CursorPayload | None = None


@dataclass(frozen=True, slots=True)
class Page[T]:
    """一页结果；total 最多数到 TOTAL_COUNT_CAP，超出时 total_capped 为真。"""

    items: list[T]
    has_more: bool
    total: int
    total_capped: bool = False


# ---------------------------------------------------------------- 用户


@dataclass(frozen=True, slots=True)
class UserRecord:
    id: str
    username: str
    display_name: str
    email: str | None
    status: UserStatus
    password_hash: str | None
    must_change_password: bool
    failed_login_count: int
    locked_until: datetime | None
    last_login_at: datetime | None
    last_login_ip: str | None
    source: str
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    @property
    def is_active(self) -> bool:
        return self.status == UserStatus.ACTIVE and self.deleted_at is None

    def is_locked(self, now: datetime) -> bool:
        return self.locked_until is not None and self.locked_until > now


@dataclass(frozen=True, slots=True)
class LoginReserved:
    """reserve_login_attempt 占到了名额：这次尝试先按一次失败计入，密码正确时由登录成功清零。

    attempt 是计入后的连续失败次数，触发锁定时就是触发锁定的那个次数（存储里的计数此时已清零）；
    locks 表示这次占名额触发了锁定。

    password_hash、status 取自占名额时锁住的那一行（最新提交的版本）。登录用它们校验密码、
    判断停用，不用请求开头读到的用户记录：两次读之间改密、重置或停用可能已经提交。
    """

    attempt: int
    locks: bool
    password_hash: str | None
    status: UserStatus

    @property
    def is_active(self) -> bool:
        # 已删除的用户占不到名额（返回 None），这里只需看状态
        return self.status == UserStatus.ACTIVE


@dataclass(frozen=True, slots=True)
class LoginLocked:
    """reserve_login_attempt 没占到名额：账号在锁定期内，存储什么都没改。"""


@dataclass(frozen=True, slots=True)
class NewUser:
    username: str
    display_name: str
    password_hash: str
    email: str | None = None
    must_change_password: bool = True
    created_by: str | None = None
    source: str = "local"


class UserPatch(TypedDict, total=False):
    display_name: str
    email: str | None
    status: UserStatus
    password_hash: str
    must_change_password: bool
    password_changed_at: datetime
    failed_login_count: int
    locked_until: datetime | None
    last_login_at: datetime
    last_login_ip: str | None


@dataclass(frozen=True, slots=True)
class UserFilter:
    """q 模糊匹配用户名、姓名、邮箱；group_id 匹配直属成员，include_descendants 时含下级部门。"""

    q: str | None = None
    status: UserStatus | None = None
    group_id: str | None = None
    include_descendants: bool = False
    role_id: str | None = None


class UserStore(Protocol):
    async def get_user(self, user_id: str) -> UserRecord | None: ...

    async def get_user_by_username(self, username: str) -> UserRecord | None: ...

    async def list_users_by_ids(
        self, user_ids: Collection[str], *, include_deleted: bool = False
    ) -> list[UserRecord]: ...

    async def list_users(self, filters: UserFilter, page: PageRequest) -> Page[UserRecord]:
        """按 created_at 倒序、id 倒序翻页。"""
        ...

    async def search_users(self, q: str, limit: int) -> list[UserRecord]:
        """只返回启用中的用户，用于选人。

        只匹配用户名和姓名，不匹配邮箱：选人结果不含邮箱，按邮箱匹配就能逐字符试出别人的邮箱。
        """
        ...

    async def create_user(self, data: NewUser) -> UserRecord: ...

    async def update_user(self, user_id: str, patch: UserPatch) -> UserRecord | None: ...

    async def reserve_login_attempt(
        self, user_id: str, *, max_failures: int, now: datetime, locked_until: datetime
    ) -> LoginReserved | LoginLocked | None:
        """校验密码之前原子地占一次登录尝试名额。

        - 用户不存在或已删除：None；
        - 锁定期内（locked_until > now）：LoginLocked，什么都不改；
        - 否则失败次数 +1，达到 max_failures 时锁定到 locked_until 并把计数清零：LoginReserved，
          带上这一行此刻的密码哈希和状态。

        只改失败计数、锁定时间和 updated_at。同一用户的并发调用逐个生效（SQL 实现是一条
        带行锁的语句，行锁持有到事务提交），每个锁定周期最多放出 max_failures 个名额。
        """
        ...

    async def soft_delete_user(self, user_id: str, at: datetime) -> bool: ...


# ---------------------------------------------------------------- 部门


@dataclass(frozen=True, slots=True)
class GroupRecord:
    id: str
    name: str
    parent_id: str | None
    sort_order: int
    source: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class NewGroup:
    name: str
    parent_id: str | None = None
    sort_order: int = 0


class GroupPatch(TypedDict, total=False):
    name: str
    sort_order: int


class GroupStore(Protocol):
    async def list_groups(self) -> list[GroupRecord]:
        """全部部门，按 sort_order、name 排序。"""
        ...

    async def list_groups_by_ids(self, group_ids: Collection[str]) -> list[GroupRecord]: ...

    async def get_group(self, group_id: str) -> GroupRecord | None: ...

    async def create_group(self, data: NewGroup) -> GroupRecord:
        """同时写入闭包表（自身 depth=0 + 全部上级）。同级重名抛 DuplicateError。"""
        ...

    async def update_group(self, group_id: str, patch: GroupPatch) -> GroupRecord | None: ...

    async def move_group(self, group_id: str, new_parent_id: str | None) -> GroupRecord | None:
        """改上级并重建整棵子树的闭包路径；调用方已保证不会成环。"""
        ...

    async def delete_group(self, group_id: str) -> bool:
        """调用方已保证没有下级部门和成员。"""
        ...

    async def list_descendant_group_ids(
        self, group_id: str, *, for_update: bool = False
    ) -> frozenset[str]:
        """含自身。for_update：先取部门树写锁（与建部门、移动部门串行，到事务结束）再读。"""
        ...

    async def list_ancestor_group_ids(self, group_ids: Collection[str]) -> frozenset[str]:
        """含自身。"""
        ...

    async def count_child_groups(self, group_id: str) -> int: ...

    async def count_members_by_group(self) -> dict[str, int]:
        """各部门直属成员数（不含已删除用户）。"""
        ...

    async def list_group_members(
        self,
        group_id: str,
        *,
        include_descendants: bool,
        q: str | None,
        page: PageRequest,
    ) -> Page[UserRecord]:
        """部门成员（不含已删除用户）。q 只按用户名、姓名匹配，不按邮箱：成员结果不含邮箱。"""
        ...

    async def add_group_members(self, group_id: str, user_ids: Collection[str]) -> int:
        """已在部门里的忽略，返回新增人数。"""
        ...

    async def remove_group_member(self, group_id: str, user_id: str) -> bool: ...

    async def list_user_group_ids(self, user_id: str) -> frozenset[str]:
        """直属部门。"""
        ...

    async def list_groups_for_users(
        self, user_ids: Collection[str]
    ) -> dict[str, list[GroupRecord]]:
        """各用户的直属部门。"""
        ...

    async def set_user_groups(self, user_id: str, group_ids: Collection[str]) -> None: ...

    async def remove_user_from_all_groups(self, user_id: str) -> int: ...

    async def search_groups(self, q: str, limit: int) -> list[GroupRecord]: ...


# ---------------------------------------------------------------- 角色


@dataclass(frozen=True, slots=True)
class RoleRecord:
    id: str
    name: str
    description: str
    is_system: bool
    permissions: frozenset[str]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class NewRole:
    name: str
    description: str
    permissions: frozenset[str]
    created_by: str | None = None


class RolePatch(TypedDict, total=False):
    name: str
    description: str
    permissions: frozenset[str]


@dataclass(frozen=True, slots=True)
class BindingRecord:
    role_id: str
    subject: Subject
    granted_by: str | None
    granted_at: datetime


@dataclass(frozen=True, slots=True)
class BindingCounts:
    users: int
    groups: int


class RoleStore(Protocol):
    async def list_roles(self) -> list[RoleRecord]:
        """系统角色在前，其余按创建时间。"""
        ...

    async def get_role(self, role_id: str, *, for_update: bool = False) -> RoleRecord | None:
        """for_update：先锁住角色行（到事务结束）再读权限码；改角色、分配给部门前先锁再检查。"""
        ...

    async def list_roles_by_ids(self, role_ids: Collection[str]) -> list[RoleRecord]: ...

    async def create_role(self, data: NewRole) -> RoleRecord:
        """角色名重复抛 DuplicateError。"""
        ...

    async def update_role(self, role_id: str, patch: RolePatch) -> RoleRecord | None:
        """permissions 为整体替换。"""
        ...

    async def delete_role(self, role_id: str) -> bool:
        """同时删除该角色的全部绑定。"""
        ...

    async def count_bindings_by_role(self) -> dict[str, BindingCounts]: ...

    async def list_role_bindings(self, role_id: str) -> list[BindingRecord]: ...

    async def add_role_binding(self, binding: BindingRecord) -> bool:
        """已存在返回 False。"""
        ...

    async def remove_role_binding(self, role_id: str, subject: Subject) -> bool: ...

    async def add_role_bindings(self, bindings: Collection[BindingRecord]) -> int:
        """批量绑定（如一次给用户设置多个角色）；已存在的跳过，返回新增数量。"""
        ...

    async def remove_role_bindings(self, subject: Subject, role_ids: Collection[str]) -> int:
        """批量撤销某个主体的多个角色，返回删除数量；role_ids 为空时返回 0。"""
        ...

    async def list_roles_for_subjects(self, subjects: Collection[Subject]) -> list[RoleRecord]:
        """绑定到任一主体的角色（去重）。"""
        ...

    async def list_user_roles(self, user_ids: Collection[str]) -> dict[str, list[RoleRecord]]:
        """各用户直接绑定的角色（不含经部门获得的）。"""
        ...

    async def delete_subject_bindings(self, subject: Subject) -> int: ...

    async def count_active_super_admins(self) -> int:
        """直接绑定超级管理员、状态启用且未删除的用户数。"""
        ...

    async def lock_super_admins(self) -> None:
        """在当前事务里串行化「减少超级管理员」的操作（SQL 实现为事务级咨询锁，内存实现为空操作）。

        停用、删除超级管理员或撤销超级管理员角色前，先调用它再 count_active_super_admins：
        否则两个并发请求各自看到 2 个、各减掉 1 个，最后一个也没了。
        """
        ...


# ---------------------------------------------------------------- 资源授权


@dataclass(frozen=True, slots=True)
class GrantRecord:
    resource_type: ResourceType
    resource_id: str
    subject: Subject
    level: Level
    granted_by: str | None
    granted_at: datetime


class GrantStore(Protocol):
    async def list_resource_grants(
        self, resource_type: ResourceType, resource_id: str
    ) -> list[GrantRecord]: ...

    async def get_resource_grant(
        self, resource_type: ResourceType, resource_id: str, subject: Subject
    ) -> GrantRecord | None: ...

    async def upsert_resource_grant(self, grant: GrantRecord) -> GrantRecord: ...

    async def delete_resource_grant(
        self, resource_type: ResourceType, resource_id: str, subject: Subject
    ) -> bool: ...

    async def delete_resource_grants(self, resource_type: ResourceType, resource_id: str) -> int:
        """资源删除时清理。"""
        ...

    async def delete_subject_grants(self, subject: Subject) -> int:
        """用户、部门删除时清理。"""
        ...

    async def delete_subject_resource_grants(
        self, subject: Subject, resources: Collection[tuple[ResourceType, str]]
    ) -> int:
        """批量转移所有权后，一次删掉新所有者在这些资源（可跨类型）上原有的授权行。

        resources 为 (资源类型, 资源 id)；为空时返回 0、不访问数据库。
        """
        ...

    async def list_max_grant_levels(
        self,
        resource_type: ResourceType,
        resource_ids: Collection[str],
        subjects: Collection[Subject],
    ) -> dict[str, Level]:
        """每个资源上，任一主体获得的最高级别；没有授权的资源不出现在结果里。"""
        ...


class IamStore(UserStore, GroupStore, RoleStore, GrantStore, Protocol):
    """IAM 全部持久化端口。"""


# ---------------------------------------------------------------- 会话


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """session_id 是会话令牌的 SHA-256 十六进制摘要，原始令牌只出现在 Cookie 里。"""

    session_id: str
    user_id: str
    created_at: datetime
    last_seen_at: datetime
    ip: str | None
    user_agent: str | None


class SessionStore(Protocol):
    async def create_session(
        self, user_id: str, *, ip: str | None, user_agent: str | None
    ) -> tuple[str, SessionRecord]:
        """返回（原始令牌, 会话记录）。"""
        ...

    async def resolve_session(self, token: str) -> SessionRecord | None:
        """校验闲置与绝对超时，有效时续期闲置时间；无效返回 None。"""
        ...

    async def revoke_session(self, session_id: str) -> bool: ...

    async def revoke_user_sessions(
        self, user_id: str, *, except_session_id: str | None = None
    ) -> int: ...

    async def list_user_sessions(self, user_id: str) -> list[SessionRecord]:
        """按最近活跃倒序，不含已过期。"""
        ...
