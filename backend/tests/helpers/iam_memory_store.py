"""IamStore 的内存实现：单测替身，语义与 SQL 实现一致（两者跑同一套契约 iam_store_contract）。

与 SQL 实现对齐的要点：
- 唯一约束：未删除用户的用户名、同一上级下的部门名、角色名；冲突抛 DuplicateError，状态不变。
- 部门向下继承：下级部门按上级链计算，等价于闭包表。
- 软删除的用户只在 list_users_by_ids(include_deleted=True) 里出现。
- 用户列表按 created_at 倒序、id 倒序键集翻页；total 最多数到 total_cap。
- 批量读取：请求的每个 id 都有键（list_groups_for_users、list_user_roles），
  计数覆盖全部部门 / 角色（count_members_by_group、count_bindings_by_role）。
- 非法输入（未知 patch 字段、超级管理员绑定部门、级别超出查看~管理、全员主体 id 不是 '*'）
  抛 ValueError；SQL 实现在执行语句前做同样的校验。
- 批量绑定 add_role_bindings 先校验整批，任何一条不合法整批不写；已存在的、批内重复的只算一次。
- lock_super_admins 是空操作（SQL 实现为事务级咨询锁）。
- reserve_login_attempt 读和写之间不 await，事件循环里不会被别的协程插进来，
  与 SQL 实现的单条加锁语句一样原子；锁定判断与 UserRecord.is_locked 一致（到点即解锁）。
- 外键类错误（上级部门不存在、角色不存在、删除有下级的部门、移到自己或下级下面）抛 ValueError；
  SQL 实现此时抛 IntegrityError。调用方本应先检查，契约不覆盖这一类。

测试辅助：
- InMemoryIamStore(seed_default_roles=True, total_cap=TOTAL_COUNT_CAP, clock=None)
- with_total_cap(cap)：共享同一份数据、total 最多数到 cap 的视图；
- password_changed_at(user_id)：UserRecord 没有这一列，断言改密时用；
- seed_user(...)：一步建好用户，可带状态、直属部门、直接绑定的角色。
"""

from __future__ import annotations

import copy
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

from app.core.errors import AppError
from app.core.pagination import TOTAL_COUNT_CAP, CursorPayload
from app.core.utils.ids import new_prefixed_id
from app.iam.permissions import (
    DEFAULT_ROLES,
    EVERYONE_SUBJECT_ID,
    SUPER_ADMIN_ROLE_ID,
    Level,
    ResourceType,
    Subject,
    SubjectType,
)
from app.iam.ports import (
    BindingCounts,
    BindingRecord,
    DuplicateError,
    GrantRecord,
    GroupPatch,
    GroupRecord,
    LoginLocked,
    LoginReserved,
    NewGroup,
    NewRole,
    NewUser,
    Page,
    PageRequest,
    RolePatch,
    RoleRecord,
    UserFilter,
    UserPatch,
    UserRecord,
    UserStatus,
)

_USER_PATCH_FIELDS = UserPatch.__required_keys__ | UserPatch.__optional_keys__
_GROUP_PATCH_FIELDS = GroupPatch.__required_keys__ | GroupPatch.__optional_keys__
_ROLE_PATCH_FIELDS = RolePatch.__required_keys__ | RolePatch.__optional_keys__
_STORABLE_LEVELS = frozenset({Level.VIEW, Level.USE, Level.EDIT, Level.MANAGE})
_BINDABLE_TYPES = frozenset({SubjectType.USER, SubjectType.GROUP})
_LOCAL_SOURCE = "local"
_SEED_PASSWORD_HASH = "test-password-hash"

_BindingKey = tuple[str, str, str]  # (role_id, subject_type, subject_id)
_GrantKey = tuple[str, str, str, str]  # (resource_type, resource_id, subject_type, subject_id)


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _clean_query(q: str | None) -> str | None:
    stripped = q.strip() if q is not None else ""
    return stripped or None


def _text_matches(user: UserRecord, q: str) -> bool:
    needle = q.lower()
    fields = (user.username, user.display_name, user.email or "")
    return any(needle in value.lower() for value in fields)


def _picker_matches(user: UserRecord, q: str) -> bool:
    """选人、部门成员只按用户名和姓名匹配，不按邮箱（结果不含邮箱，与 SQL 实现一致）。"""
    needle = q.lower()
    return needle in user.username.lower() or needle in user.display_name.lower()


def _cursor_boundary(after: CursorPayload) -> tuple[datetime, str]:
    try:
        return _as_utc(datetime.fromisoformat(after.sort_value)), after.id
    except ValueError as exc:
        raise AppError(
            status_code=HTTPStatus.BAD_REQUEST,
            code="INVALID_CURSOR",
            title="分页游标无效",
            detail="无法解析请求传入的分页 cursor 参数",
        ) from exc


def _checked_patch(patch: Mapping[str, object], allowed: frozenset[str]) -> dict[str, Any]:
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise ValueError(f"不支持修改的字段: {', '.join(unknown)}")
    return {k: _as_utc(v) if isinstance(v, datetime) else v for k, v in patch.items()}


def _subject(subject: Subject) -> Subject:
    return Subject(SubjectType(subject.type), subject.id)


def _subject_key(subject: Subject) -> tuple[str, str]:
    return SubjectType(subject.type).value, subject.id


def _grant_key(resource_type: ResourceType, resource_id: str, subject: Subject) -> _GrantKey:
    return (ResourceType(resource_type).value, resource_id, *_subject_key(subject))


def _newest_first(users: Iterable[UserRecord]) -> list[UserRecord]:
    return sorted(users, key=lambda u: (u.created_at, u.id), reverse=True)


def _group_order(groups: Iterable[GroupRecord]) -> list[GroupRecord]:
    return sorted(groups, key=lambda g: (g.sort_order, g.name, g.id))


def _role_order(roles: Iterable[RoleRecord]) -> list[RoleRecord]:
    return sorted(roles, key=lambda r: (not r.is_system, r.created_at, r.id))


def _subject_order(record: BindingRecord | GrantRecord) -> tuple[datetime, str, str]:
    return (record.granted_at, *_subject_key(record.subject))


@dataclass
class _State:
    """全部数据；with_total_cap 的视图共享同一个 _State。记录都是不可变对象，修改即替换。"""

    users: dict[str, UserRecord] = field(default_factory=dict)
    password_changed_at: dict[str, datetime] = field(default_factory=dict)
    groups: dict[str, GroupRecord] = field(default_factory=dict)
    members: set[tuple[str, str]] = field(default_factory=set)  # (group_id, user_id)
    roles: dict[str, RoleRecord] = field(default_factory=dict)
    bindings: dict[_BindingKey, BindingRecord] = field(default_factory=dict)
    grants: dict[_GrantKey, GrantRecord] = field(default_factory=dict)


class InMemoryIamStore:
    def __init__(
        self,
        *,
        seed_default_roles: bool = True,
        total_cap: int = TOTAL_COUNT_CAP,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._state = _State()
        self._total_cap = total_cap
        self._clock = clock or _utcnow
        if seed_default_roles:
            now = self._now()
            for seed in DEFAULT_ROLES:
                self._state.roles[seed.id] = RoleRecord(
                    id=seed.id,
                    name=seed.name,
                    description=seed.description,
                    is_system=seed.is_system,
                    permissions=frozenset(seed.permissions),
                    created_at=now,
                    updated_at=now,
                )

    # ------------------------------------------------------------ 测试辅助

    def with_total_cap(self, cap: int) -> InMemoryIamStore:
        """共享同一份数据、total 最多数到 cap 的视图（验证 total_capped 不必造上万条数据）。"""
        view = copy.copy(self)
        view._total_cap = cap
        return view

    def password_changed_at(self, user_id: str) -> datetime | None:
        return self._state.password_changed_at.get(user_id)

    async def seed_user(
        self,
        username: str,
        *,
        display_name: str | None = None,
        password_hash: str | None = None,
        email: str | None = None,
        status: UserStatus = UserStatus.ACTIVE,
        must_change_password: bool = False,
        group_ids: Collection[str] = (),
        role_ids: Collection[str] = (),
    ) -> UserRecord:
        """建用户并直接设好状态、直属部门、角色；部门或角色不存在时抛 ValueError，什么都不建。"""
        missing_groups = sorted(set(group_ids) - set(self._state.groups))
        missing_roles = sorted(set(role_ids) - set(self._state.roles))
        if missing_groups or missing_roles:
            raise ValueError(f"部门或角色不存在: {', '.join(missing_groups + missing_roles)}")
        user = await self.create_user(
            NewUser(
                username=username,
                display_name=display_name or username,
                password_hash=password_hash or _SEED_PASSWORD_HASH,
                email=email,
                must_change_password=must_change_password,
            )
        )
        if status != UserStatus.ACTIVE:
            user = replace(user, status=UserStatus(status))
            self._state.users[user.id] = user
        await self.set_user_groups(user.id, group_ids)
        for role_id in role_ids:
            subject = Subject(SubjectType.USER, user.id)
            await self.add_role_binding(BindingRecord(role_id, subject, None, self._now()))
        return user

    # ------------------------------------------------------------ 用户

    async def get_user(self, user_id: str) -> UserRecord | None:
        user = self._state.users.get(user_id)
        return user if user is not None and user.deleted_at is None else None

    async def get_user_by_username(self, username: str) -> UserRecord | None:
        return next((u for u in self._alive_users() if u.username == username), None)

    async def list_users_by_ids(
        self, user_ids: Collection[str], *, include_deleted: bool = False
    ) -> list[UserRecord]:
        wanted = set(user_ids)
        found = [u for u in self._state.users.values() if u.id in wanted]
        return _newest_first(u for u in found if include_deleted or u.deleted_at is None)

    async def list_users(self, filters: UserFilter, page: PageRequest) -> Page[UserRecord]:
        return self._page(self._filter_users(filters), page)

    async def search_users(self, q: str, limit: int) -> list[UserRecord]:
        query = _clean_query(q)
        if query is None or limit <= 0:
            return []
        active = [u for u in self._alive_users() if u.status == UserStatus.ACTIVE]
        found = [u for u in active if _picker_matches(u, query)]
        return sorted(found, key=lambda u: (u.username, u.id))[:limit]

    async def create_user(self, data: NewUser) -> UserRecord:
        if any(u.username == data.username for u in self._alive_users()):
            raise DuplicateError("username")
        now = self._now()
        user = UserRecord(
            id=new_prefixed_id("usr"),
            username=data.username,
            display_name=data.display_name,
            email=data.email,
            status=UserStatus.ACTIVE,
            password_hash=data.password_hash,
            must_change_password=data.must_change_password,
            failed_login_count=0,
            locked_until=None,
            last_login_at=None,
            last_login_ip=None,
            source=data.source or _LOCAL_SOURCE,
            created_at=now,
            updated_at=now,
        )
        self._state.users[user.id] = user
        return user

    async def update_user(self, user_id: str, patch: UserPatch) -> UserRecord | None:
        values = _checked_patch(patch, _USER_PATCH_FIELDS)
        if "status" in values:
            values["status"] = UserStatus(values["status"])
        user = await self.get_user(user_id)
        if user is None or not values:
            return user
        if "password_changed_at" in values:
            self._state.password_changed_at[user_id] = values.pop("password_changed_at")
        updated = replace(user, **values, updated_at=self._now())
        self._state.users[user_id] = updated
        return updated

    async def reserve_login_attempt(
        self, user_id: str, *, max_failures: int, now: datetime, locked_until: datetime
    ) -> LoginReserved | LoginLocked | None:
        # 直接读 _state、中间没有 await：判断锁定、读出计数到写回之间不会让出事件循环。
        # 哈希和状态取自此刻的最新记录，与 SQL 实现返回锁住那一行的值一致
        user = self._state.users.get(user_id)
        if user is None or user.deleted_at is not None:
            return None
        if user.is_locked(_as_utc(now)):
            return LoginLocked()
        attempt = user.failed_login_count + 1
        locks = attempt >= max_failures
        self._state.users[user_id] = replace(
            user,
            failed_login_count=0 if locks else attempt,
            locked_until=_as_utc(locked_until) if locks else user.locked_until,
            updated_at=self._now(),
        )
        return LoginReserved(
            attempt=attempt, locks=locks, password_hash=user.password_hash, status=user.status
        )

    async def soft_delete_user(self, user_id: str, at: datetime) -> bool:
        user = await self.get_user(user_id)
        if user is None:
            return False
        self._state.users[user_id] = replace(user, deleted_at=_as_utc(at), updated_at=self._now())
        return True

    # ------------------------------------------------------------ 部门

    async def list_groups(self) -> list[GroupRecord]:
        return _group_order(self._state.groups.values())

    async def list_groups_by_ids(self, group_ids: Collection[str]) -> list[GroupRecord]:
        wanted = set(group_ids)
        return _group_order(g for g in self._state.groups.values() if g.id in wanted)

    async def get_group(self, group_id: str) -> GroupRecord | None:
        return self._state.groups.get(group_id)

    async def create_group(self, data: NewGroup) -> GroupRecord:
        self._require_group(data.parent_id)
        self._ensure_group_name_free(data.parent_id, data.name, exclude=None)
        now = self._now()
        group = GroupRecord(
            id=new_prefixed_id("grp"),
            name=data.name,
            parent_id=data.parent_id,
            sort_order=data.sort_order,
            source=_LOCAL_SOURCE,
            created_at=now,
            updated_at=now,
        )
        self._state.groups[group.id] = group
        return group

    async def update_group(self, group_id: str, patch: GroupPatch) -> GroupRecord | None:
        values = _checked_patch(patch, _GROUP_PATCH_FIELDS)
        group = self._state.groups.get(group_id)
        if group is None or not values:
            return group
        if "name" in values:
            self._ensure_group_name_free(group.parent_id, values["name"], exclude=group_id)
        updated = replace(group, **values, updated_at=self._now())
        self._state.groups[group_id] = updated
        return updated

    async def move_group(self, group_id: str, new_parent_id: str | None) -> GroupRecord | None:
        group = self._state.groups.get(group_id)
        if group is None or group.parent_id == new_parent_id:
            return group
        self._require_group(new_parent_id)
        if new_parent_id is not None and group_id in self._ancestor_chain(new_parent_id):
            raise ValueError("不能移到自己或下级部门下面")
        self._ensure_group_name_free(new_parent_id, group.name, exclude=group_id)
        moved = replace(group, parent_id=new_parent_id, updated_at=self._now())
        self._state.groups[group_id] = moved
        return moved

    async def delete_group(self, group_id: str) -> bool:
        if group_id not in self._state.groups:
            return False
        if any(g.parent_id == group_id for g in self._state.groups.values()):
            raise ValueError("部门还有下级部门，不能删除")
        del self._state.groups[group_id]
        # 与外键级联一致：成员关系随部门删除
        self._state.members = {(g, u) for g, u in self._state.members if g != group_id}
        return True

    async def list_descendant_group_ids(
        self, group_id: str, *, for_update: bool = False
    ) -> frozenset[str]:
        """内存实现没有并发事务，for_update 不用加锁。"""
        return frozenset(self._descendants(group_id))

    async def list_ancestor_group_ids(self, group_ids: Collection[str]) -> frozenset[str]:
        return frozenset(a for group_id in group_ids for a in self._ancestor_chain(group_id))

    async def count_child_groups(self, group_id: str) -> int:
        return sum(1 for g in self._state.groups.values() if g.parent_id == group_id)

    async def count_members_by_group(self) -> dict[str, int]:
        alive = {u.id for u in self._alive_users()}
        counts = Counter(g for g, u in self._state.members if u in alive)
        return {group_id: counts[group_id] for group_id in self._state.groups}

    async def list_group_members(
        self,
        group_id: str,
        *,
        include_descendants: bool,
        q: str | None,
        page: PageRequest,
    ) -> Page[UserRecord]:
        filters = UserFilter(group_id=group_id, include_descendants=include_descendants)
        members = self._filter_users(filters)
        query = _clean_query(q)
        if query is not None:
            members = [u for u in members if _picker_matches(u, query)]
        return self._page(members, page)

    async def add_group_members(self, group_id: str, user_ids: Collection[str]) -> int:
        if group_id not in self._state.groups:
            return 0
        alive = {u.id for u in self._alive_users()}
        added = {(group_id, u) for u in user_ids if u in alive} - self._state.members
        self._state.members |= added
        return len(added)

    async def remove_group_member(self, group_id: str, user_id: str) -> bool:
        if (group_id, user_id) not in self._state.members:
            return False
        self._state.members.discard((group_id, user_id))
        return True

    async def list_user_group_ids(self, user_id: str) -> frozenset[str]:
        return frozenset(g for g, u in self._state.members if u == user_id)

    async def list_groups_for_users(
        self, user_ids: Collection[str]
    ) -> dict[str, list[GroupRecord]]:
        result: dict[str, list[GroupRecord]] = {}
        for user_id in dict.fromkeys(user_ids):
            group_ids = await self.list_user_group_ids(user_id)
            result[user_id] = await self.list_groups_by_ids(group_ids)
        return result

    async def set_user_groups(self, user_id: str, group_ids: Collection[str]) -> None:
        wanted = set(group_ids)
        kept = {(g, u) for g, u in self._state.members if u != user_id or g in wanted}
        if await self.get_user(user_id) is not None:
            kept |= {(g, user_id) for g in wanted if g in self._state.groups}
        self._state.members = kept

    async def remove_user_from_all_groups(self, user_id: str) -> int:
        mine = {(g, u) for g, u in self._state.members if u == user_id}
        self._state.members -= mine
        return len(mine)

    async def search_groups(self, q: str, limit: int) -> list[GroupRecord]:
        query = _clean_query(q)
        if query is None or limit <= 0:
            return []
        found = [g for g in self._state.groups.values() if query.lower() in g.name.lower()]
        return _group_order(found)[:limit]

    # ------------------------------------------------------------ 角色

    async def list_roles(self) -> list[RoleRecord]:
        return _role_order(self._state.roles.values())

    async def get_role(self, role_id: str, *, for_update: bool = False) -> RoleRecord | None:
        """内存实现没有并发事务，for_update 不用加锁。"""
        return self._state.roles.get(role_id)

    async def list_roles_by_ids(self, role_ids: Collection[str]) -> list[RoleRecord]:
        wanted = set(role_ids)
        return _role_order(r for r in self._state.roles.values() if r.id in wanted)

    async def create_role(self, data: NewRole) -> RoleRecord:
        self._ensure_role_name_free(data.name, exclude=None)
        now = self._now()
        role = RoleRecord(
            id=new_prefixed_id("role"),
            name=data.name,
            description=data.description,
            is_system=False,
            permissions=frozenset(data.permissions),
            created_at=now,
            updated_at=now,
        )
        self._state.roles[role.id] = role
        return role

    async def update_role(self, role_id: str, patch: RolePatch) -> RoleRecord | None:
        values = _checked_patch(patch, _ROLE_PATCH_FIELDS)
        role = self._state.roles.get(role_id)
        if role is None or not values:
            return role
        if "name" in values:
            self._ensure_role_name_free(values["name"], exclude=role_id)
        if "permissions" in values:
            values["permissions"] = frozenset(values["permissions"])
        updated = replace(role, **values, updated_at=self._now())
        self._state.roles[role_id] = updated
        return updated

    async def delete_role(self, role_id: str) -> bool:
        if self._state.roles.pop(role_id, None) is None:
            return False
        bindings = self._state.bindings
        self._state.bindings = {k: b for k, b in bindings.items() if k[0] != role_id}
        return True

    async def count_bindings_by_role(self) -> dict[str, BindingCounts]:
        users = Counter(k[0] for k in self._state.bindings if k[1] == SubjectType.USER.value)
        groups = Counter(k[0] for k in self._state.bindings if k[1] == SubjectType.GROUP.value)
        return {r: BindingCounts(users=users[r], groups=groups[r]) for r in self._state.roles}

    async def list_role_bindings(self, role_id: str) -> list[BindingRecord]:
        found = [b for k, b in self._state.bindings.items() if k[0] == role_id]
        return sorted(found, key=_subject_order)

    async def add_role_binding(self, binding: BindingRecord) -> bool:
        return await self.add_role_bindings([binding]) == 1

    async def add_role_bindings(self, bindings: Collection[BindingRecord]) -> int:
        """先校验整批再写：任何一条不合法就整批不写（与 SQL 一条 INSERT 的原子性一致）。"""
        checked = [self._checked_binding(binding) for binding in bindings]
        fresh: dict[_BindingKey, BindingRecord] = {}
        for key, stored in checked:
            if key not in self._state.bindings:
                fresh.setdefault(key, stored)
        self._state.bindings.update(fresh)
        return len(fresh)

    async def remove_role_binding(self, role_id: str, subject: Subject) -> bool:
        return await self.remove_role_bindings(subject, [role_id]) == 1

    async def remove_role_bindings(self, subject: Subject, role_ids: Collection[str]) -> int:
        target = _subject_key(subject)
        found = {(role_id, *target) for role_id in role_ids} & self._state.bindings.keys()
        for key in found:
            del self._state.bindings[key]
        return len(found)

    async def list_roles_for_subjects(self, subjects: Collection[Subject]) -> list[RoleRecord]:
        keys = {_subject_key(s) for s in subjects}
        role_ids = {k[0] for k in self._state.bindings if (k[1], k[2]) in keys}
        return await self.list_roles_by_ids(role_ids)

    async def list_user_roles(self, user_ids: Collection[str]) -> dict[str, list[RoleRecord]]:
        result: dict[str, list[RoleRecord]] = {}
        for user_id in dict.fromkeys(user_ids):
            result[user_id] = await self.list_roles_for_subjects(
                [Subject(SubjectType.USER, user_id)]
            )
        return result

    async def delete_subject_bindings(self, subject: Subject) -> int:
        target = _subject_key(subject)
        doomed = [k for k in self._state.bindings if (k[1], k[2]) == target]
        for key in doomed:
            del self._state.bindings[key]
        return len(doomed)

    async def count_active_super_admins(self) -> int:
        bindings = self._state.bindings
        admins = {k[2] for k in bindings if k[:2] == (SUPER_ADMIN_ROLE_ID, SubjectType.USER.value)}
        alive = self._alive_users()
        return sum(1 for u in alive if u.id in admins and u.status == UserStatus.ACTIVE)

    async def lock_super_admins(self) -> None:
        """内存实现没有并发事务，空操作。"""

    # ------------------------------------------------------------ 资源授权

    async def list_resource_grants(
        self, resource_type: ResourceType, resource_id: str
    ) -> list[GrantRecord]:
        prefix = (ResourceType(resource_type).value, resource_id)
        found = [g for k, g in self._state.grants.items() if k[:2] == prefix]
        return sorted(found, key=_subject_order)

    async def get_resource_grant(
        self, resource_type: ResourceType, resource_id: str, subject: Subject
    ) -> GrantRecord | None:
        return self._state.grants.get(_grant_key(resource_type, resource_id, subject))

    async def upsert_resource_grant(self, grant: GrantRecord) -> GrantRecord:
        subject = _subject(grant.subject)
        if Level(grant.level) not in _STORABLE_LEVELS:
            raise ValueError(f"授权级别只能是查看到管理，收到 {int(grant.level)}")
        if subject.type == SubjectType.EVERYONE and subject.id != EVERYONE_SUBJECT_ID:
            raise ValueError("全员主体的 id 必须是 '*'")
        stored = GrantRecord(
            resource_type=ResourceType(grant.resource_type),
            resource_id=grant.resource_id,
            subject=subject,
            level=Level(grant.level),
            granted_by=grant.granted_by,
            granted_at=_as_utc(grant.granted_at),
        )
        self._state.grants[_grant_key(stored.resource_type, stored.resource_id, subject)] = stored
        return stored

    async def delete_resource_grant(
        self, resource_type: ResourceType, resource_id: str, subject: Subject
    ) -> bool:
        key = _grant_key(resource_type, resource_id, subject)
        return self._state.grants.pop(key, None) is not None

    async def delete_resource_grants(self, resource_type: ResourceType, resource_id: str) -> int:
        prefix = (ResourceType(resource_type).value, resource_id)
        return self._drop_grants([k for k in self._state.grants if k[:2] == prefix])

    async def delete_subject_grants(self, subject: Subject) -> int:
        target = _subject_key(subject)
        return self._drop_grants([k for k in self._state.grants if k[2:] == target])

    async def delete_subject_resource_grants(
        self, subject: Subject, resources: Collection[tuple[ResourceType, str]]
    ) -> int:
        target = _subject_key(subject)
        wanted = {(ResourceType(kind).value, resource_id) for kind, resource_id in resources}
        doomed = [k for k in self._state.grants if k[:2] in wanted and k[2:] == target]
        return self._drop_grants(doomed)

    async def list_max_grant_levels(
        self,
        resource_type: ResourceType,
        resource_ids: Collection[str],
        subjects: Collection[Subject],
    ) -> dict[str, Level]:
        kind = ResourceType(resource_type).value
        wanted = set(resource_ids)
        keys = {_subject_key(s) for s in subjects}
        best: dict[str, Level] = {}
        for (rtype, rid, stype, sid), grant in self._state.grants.items():
            if rtype == kind and rid in wanted and (stype, sid) in keys:
                best[rid] = max(best.get(rid, grant.level), grant.level)
        return best

    # ------------------------------------------------------------ 内部

    def _now(self) -> datetime:
        return _as_utc(self._clock())

    def _alive_users(self) -> list[UserRecord]:
        return [u for u in self._state.users.values() if u.deleted_at is None]

    def _filter_users(self, filters: UserFilter) -> list[UserRecord]:
        users = self._alive_users()
        q = _clean_query(filters.q)
        if q is not None:
            users = [u for u in users if _text_matches(u, q)]
        if filters.status is not None:
            status = UserStatus(filters.status)
            users = [u for u in users if u.status == status]
        if filters.group_id is not None:
            groups = (
                self._descendants(filters.group_id)
                if filters.include_descendants
                else {filters.group_id}
            )
            members = {u for g, u in self._state.members if g in groups}
            users = [u for u in users if u.id in members]
        if filters.role_id is not None:
            role_key = (filters.role_id, SubjectType.USER.value)
            bound = {k[2] for k in self._state.bindings if k[:2] == role_key}
            users = [u for u in users if u.id in bound]
        return users

    def _page(self, users: list[UserRecord], page: PageRequest) -> Page[UserRecord]:
        ordered = _newest_first(users)
        total, capped = min(len(ordered), self._total_cap), len(ordered) > self._total_cap
        if page.after is not None:
            boundary = _cursor_boundary(page.after)
            ordered = [u for u in ordered if (u.created_at, u.id) < boundary]
        limit = max(page.limit, 0)
        return Page(
            items=ordered[:limit], has_more=len(ordered) > limit, total=total, total_capped=capped
        )

    def _ancestor_chain(self, group_id: str) -> list[str]:
        """自身加全部上级（不存在的部门为空），等价于闭包表里 descendant_id = group_id 的行。"""
        chain: list[str] = []
        current: str | None = group_id
        while current is not None and current in self._state.groups and current not in chain:
            chain.append(current)
            current = self._state.groups[current].parent_id
        return chain

    def _descendants(self, group_id: str) -> set[str]:
        return {g for g in self._state.groups if group_id in self._ancestor_chain(g)}

    def _require_group(self, group_id: str | None) -> None:
        if group_id is not None and group_id not in self._state.groups:
            raise ValueError(f"上级部门不存在: {group_id}")

    def _ensure_group_name_free(
        self, parent_id: str | None, name: str, *, exclude: str | None
    ) -> None:
        for group in self._state.groups.values():
            if group.parent_id == parent_id and group.name == name and group.id != exclude:
                raise DuplicateError("group_name")

    def _ensure_role_name_free(self, name: str, *, exclude: str | None) -> None:
        if any(r.name == name and r.id != exclude for r in self._state.roles.values()):
            raise DuplicateError("role_name")

    def _checked_binding(self, binding: BindingRecord) -> tuple[_BindingKey, BindingRecord]:
        """与 SQL 实现一致的绑定校验；返回主键与要存的记录（主体类型规范化、时间转 UTC）。"""
        subject = _subject(binding.subject)
        if subject.type not in _BINDABLE_TYPES:
            raise ValueError(f"角色不能绑定到 {subject.type.value}")
        if binding.role_id == SUPER_ADMIN_ROLE_ID and subject.type != SubjectType.USER:
            raise ValueError("超级管理员角色只能绑定给用户")
        if binding.role_id not in self._state.roles:
            raise ValueError(f"角色不存在: {binding.role_id}")
        key = (binding.role_id, *_subject_key(subject))
        return key, replace(binding, subject=subject, granted_at=_as_utc(binding.granted_at))

    def _drop_grants(self, keys: list[_GrantKey]) -> int:
        for key in keys:
            del self._state.grants[key]
        return len(keys)
