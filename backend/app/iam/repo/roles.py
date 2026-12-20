"""角色存储：角色与权限码、角色绑定、超级管理员计数与咨询锁。

角色行和权限码各一条查询再在内存里拼装，列表不会随角色数量产生 N+1。
批量绑定、批量撤销各一条语句，调用方不必在循环里逐条调用。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Sequence

from sqlalchemy import ColumnElement, RowMapping, delete, func, insert, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.utils.ids import new_prefixed_id
from app.iam.permissions import SUPER_ADMIN_ROLE_ID, Subject, SubjectType
from app.iam.ports import (
    BindingCounts,
    BindingRecord,
    NewRole,
    RolePatch,
    RoleRecord,
    UserStatus,
)
from app.iam.repo._common import (
    ROLE_ID_PREFIX,
    RepoBase,
    as_utc,
    checked_patch,
    guarded_write,
    subject_key,
    subject_keys,
    take_xact_lock,
    unique,
    utcnow,
)
from app.iam.tables import RoleBindingTable, RolePermissionTable, RoleTable, UserTable

ROLE_COLUMNS = (
    RoleTable.id,
    RoleTable.name,
    RoleTable.description,
    RoleTable.is_system,
    RoleTable.created_at,
    RoleTable.updated_at,
)
ROLE_ORDER = (RoleTable.is_system.desc(), RoleTable.created_at, RoleTable.id)
BINDING_COLUMNS = (
    RoleBindingTable.role_id,
    RoleBindingTable.subject_type,
    RoleBindingTable.subject_id,
    RoleBindingTable.granted_by,
    RoleBindingTable.granted_at,
)
BINDING_ORDER = (
    RoleBindingTable.granted_at,
    RoleBindingTable.subject_type,
    RoleBindingTable.subject_id,
)
ROLE_PATCH_FIELDS: frozenset[str] = RolePatch.__required_keys__ | RolePatch.__optional_keys__
BINDABLE_SUBJECT_TYPES = frozenset({SubjectType.USER, SubjectType.GROUP})
# 「减少超级管理员」用的事务级咨询锁键，取 ASCII "iam:sadm" 的 8 个字节（正的 bigint）。
# 咨询锁的键全库共用，别的功能取咨询锁时不要用这个值。
SUPER_ADMIN_LOCK_KEY = int.from_bytes(b"iam:sadm", "big")


def role_record(row: RowMapping, permissions: frozenset[str]) -> RoleRecord:
    return RoleRecord(
        id=row["id"],
        name=row["name"],
        description=row["description"],
        is_system=row["is_system"],
        permissions=permissions,
        created_at=as_utc(row["created_at"]),
        updated_at=as_utc(row["updated_at"]),
    )


def binding_record(row: RowMapping) -> BindingRecord:
    return BindingRecord(
        role_id=row["role_id"],
        subject=Subject(SubjectType(row["subject_type"]), row["subject_id"]),
        granted_by=row["granted_by"],
        granted_at=as_utc(row["granted_at"]),
    )


def validate_binding(binding: BindingRecord) -> None:
    """与表上的 CHECK 约束一致，提前拒绝：角色只绑定用户或部门，超级管理员只绑定用户。"""
    subject_type = SubjectType(binding.subject.type)
    if subject_type not in BINDABLE_SUBJECT_TYPES:
        raise ValueError(f"角色不能绑定到 {subject_type.value}")
    if binding.role_id == SUPER_ADMIN_ROLE_ID and subject_type != SubjectType.USER:
        raise ValueError("超级管理员角色只能绑定给用户")


def binding_rows(bindings: Collection[BindingRecord]) -> list[dict[str, object]]:
    """校验整批并按主键去重（保留第一条），作为一条多行 INSERT 的参数。"""
    rows: dict[tuple[str, str, str], dict[str, object]] = {}
    for binding in bindings:
        validate_binding(binding)
        subject_type, subject_id = subject_key(binding.subject)
        rows.setdefault(
            (binding.role_id, subject_type, subject_id),
            {
                "role_id": binding.role_id,
                "subject_type": subject_type,
                "subject_id": subject_id,
                "granted_by": binding.granted_by,
                "granted_at": as_utc(binding.granted_at),
            },
        )
    return list(rows.values())


def bound_to(subject: Subject) -> tuple[ColumnElement[bool], ...]:
    subject_type, subject_id = subject_key(subject)
    return (
        RoleBindingTable.subject_type == subject_type,
        RoleBindingTable.subject_id == subject_id,
    )


class RoleRepo(RepoBase):
    async def list_roles(self) -> list[RoleRecord]:
        stmt = select(*ROLE_COLUMNS).order_by(*ROLE_ORDER)
        rows = (await self._session.execute(stmt)).mappings().all()
        return await self._with_permissions(rows)

    async def get_role(self, role_id: str, *, for_update: bool = False) -> RoleRecord | None:
        """for_update 时 SELECT … FOR UPDATE：并发的改角色、分配给部门排队，前一个提交后
        后一个才拿到锁；权限码在拿到锁之后另起一条语句读，读到的是前一个提交后的结果。"""
        stmt = select(*ROLE_COLUMNS).where(RoleTable.id == role_id)
        if for_update:
            stmt = stmt.with_for_update()
        rows = (await self._session.execute(stmt)).mappings().all()
        records = await self._with_permissions(rows)
        return records[0] if records else None

    async def list_roles_by_ids(self, role_ids: Collection[str]) -> list[RoleRecord]:
        ids = unique(role_ids)
        if not ids:
            return []
        stmt = select(*ROLE_COLUMNS).where(RoleTable.id.in_(ids)).order_by(*ROLE_ORDER)
        rows = (await self._session.execute(stmt)).mappings().all()
        return await self._with_permissions(rows)

    async def create_role(self, data: NewRole) -> RoleRecord:
        """角色行先于权限码行写入（外键依赖顺序）；角色名重复时整体回滚到保存点。"""
        now = utcnow()
        role_id = new_prefixed_id(ROLE_ID_PREFIX)
        permissions = frozenset(data.permissions)
        stmt = (
            insert(RoleTable)
            .values(
                id=role_id,
                name=data.name,
                description=data.description,
                is_system=False,
                created_by=data.created_by,
                created_at=now,
                updated_at=now,
            )
            .returning(*ROLE_COLUMNS)
        )
        async with guarded_write(self._session):
            row = (await self._session.execute(stmt)).mappings().one()
            await self._insert_permissions(role_id, permissions)
        return role_record(row, permissions)

    async def update_role(self, role_id: str, patch: RolePatch) -> RoleRecord | None:
        """permissions 整体替换；只改权限码也会刷新 updated_at。空 patch 不写库。"""
        values = checked_patch(patch, ROLE_PATCH_FIELDS)
        new_permissions = values.pop("permissions", None)
        if not patch:
            return await self.get_role(role_id)
        stmt = (
            update(RoleTable)
            .where(RoleTable.id == role_id)
            .values(**values, updated_at=utcnow())
            .returning(*ROLE_COLUMNS)
            .execution_options(synchronize_session=False)
        )
        async with guarded_write(self._session):
            row = (await self._session.execute(stmt)).mappings().first()
            if row is not None and new_permissions is not None:
                await self._replace_permissions(role_id, frozenset(new_permissions))
        if row is None:
            return None
        if new_permissions is not None:
            return role_record(row, frozenset(new_permissions))
        return (await self._with_permissions([row]))[0]

    async def delete_role(self, role_id: str) -> bool:
        """权限码与全部绑定随外键级联删除。"""
        stmt = (
            delete(RoleTable)
            .where(RoleTable.id == role_id)
            .returning(RoleTable.id)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).first() is not None

    async def count_bindings_by_role(self) -> dict[str, BindingCounts]:
        """每个角色都有键（没有绑定为 0）。"""
        binding = RoleBindingTable
        stmt = (
            select(
                RoleTable.id,
                func.count().filter(binding.subject_type == SubjectType.USER.value),
                func.count().filter(binding.subject_type == SubjectType.GROUP.value),
            )
            .select_from(RoleTable)
            .outerjoin(binding, binding.role_id == RoleTable.id)
            .group_by(RoleTable.id)
        )
        rows = (await self._session.execute(stmt)).all()
        return {
            role_id: BindingCounts(users=int(users), groups=int(groups))
            for role_id, users, groups in rows
        }

    async def list_role_bindings(self, role_id: str) -> list[BindingRecord]:
        stmt = (
            select(*BINDING_COLUMNS)
            .where(RoleBindingTable.role_id == role_id)
            .order_by(*BINDING_ORDER)
        )
        rows = (await self._session.execute(stmt)).mappings().all()
        return [binding_record(row) for row in rows]

    async def add_role_binding(self, binding: BindingRecord) -> bool:
        """已存在返回 False；角色不存在时外键报错（保存点内，请求事务仍可用）。"""
        return await self.add_role_bindings([binding]) == 1

    async def add_role_bindings(self, bindings: Collection[BindingRecord]) -> int:
        """一条 INSERT … ON CONFLICT DO NOTHING；任何一条不合法或角色不存在，整批都不写。"""
        rows = binding_rows(bindings)
        if not rows:
            return 0
        stmt = (
            pg_insert(RoleBindingTable)
            .values(rows)
            .on_conflict_do_nothing()
            .returning(RoleBindingTable.role_id)
        )
        async with guarded_write(self._session):
            inserted = (await self._session.execute(stmt)).all()
        return len(inserted)

    async def remove_role_binding(self, role_id: str, subject: Subject) -> bool:
        return await self.remove_role_bindings(subject, [role_id]) == 1

    async def remove_role_bindings(self, subject: Subject, role_ids: Collection[str]) -> int:
        """一条 DELETE 撤销该主体的多个角色；role_ids 为空时不发 SQL。"""
        ids = unique(role_ids)
        if not ids:
            return 0
        stmt = (
            delete(RoleBindingTable)
            .where(*bound_to(subject), RoleBindingTable.role_id.in_(ids))
            .returning(RoleBindingTable.role_id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.execute(stmt)).all())

    async def list_roles_for_subjects(self, subjects: Collection[Subject]) -> list[RoleRecord]:
        keys = subject_keys(subjects)
        if not keys:
            return []
        bound = select(RoleBindingTable.role_id).where(
            tuple_(RoleBindingTable.subject_type, RoleBindingTable.subject_id).in_(keys)
        )
        stmt = select(*ROLE_COLUMNS).where(RoleTable.id.in_(bound)).order_by(*ROLE_ORDER)
        rows = (await self._session.execute(stmt)).mappings().all()
        return await self._with_permissions(rows)

    async def list_user_roles(self, user_ids: Collection[str]) -> dict[str, list[RoleRecord]]:
        """请求的每个用户都有键（没有角色为空列表）；只含直接绑定到用户的角色。"""
        ids = unique(user_ids)
        if not ids:
            return {}
        binding = RoleBindingTable
        stmt = (
            select(binding.subject_id.label("bound_user_id"), *ROLE_COLUMNS)
            .join(RoleTable, RoleTable.id == binding.role_id)
            .where(binding.subject_type == SubjectType.USER.value, binding.subject_id.in_(ids))
            .order_by(*ROLE_ORDER)
        )
        rows = (await self._session.execute(stmt)).mappings().all()
        permissions = await self._permissions_of([row["id"] for row in rows])
        result: dict[str, list[RoleRecord]] = {user_id: [] for user_id in ids}
        for row in rows:
            codes = permissions.get(row["id"], frozenset())
            result[row["bound_user_id"]].append(role_record(row, codes))
        return result

    async def delete_subject_bindings(self, subject: Subject) -> int:
        stmt = (
            delete(RoleBindingTable)
            .where(*bound_to(subject))
            .returning(RoleBindingTable.role_id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.execute(stmt)).all())

    async def count_active_super_admins(self) -> int:
        binding = RoleBindingTable
        stmt = (
            select(func.count())
            .select_from(binding)
            .join(UserTable, UserTable.id == binding.subject_id)
            .where(
                binding.role_id == SUPER_ADMIN_ROLE_ID,
                binding.subject_type == SubjectType.USER.value,
                UserTable.status == UserStatus.ACTIVE.value,
                UserTable.deleted_at.is_(None),
            )
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def lock_super_admins(self) -> None:
        """取事务级咨询锁：减少超级管理员的操作逐个进行；提交或回滚时自动释放，同一事务可重复取。"""
        await take_xact_lock(self._session, SUPER_ADMIN_LOCK_KEY)

    async def _with_permissions(self, rows: Sequence[RowMapping]) -> list[RoleRecord]:
        permissions = await self._permissions_of([row["id"] for row in rows])
        return [role_record(row, permissions.get(row["id"], frozenset())) for row in rows]

    async def _permissions_of(self, role_ids: Collection[str]) -> dict[str, frozenset[str]]:
        """一条查询取回多个角色的权限码。"""
        ids = unique(role_ids)
        if not ids:
            return {}
        stmt = select(RolePermissionTable.role_id, RolePermissionTable.permission).where(
            RolePermissionTable.role_id.in_(ids)
        )
        rows = (await self._session.execute(stmt)).all()
        grouped: defaultdict[str, set[str]] = defaultdict(set)
        for role_id, permission in rows:
            grouped[role_id].add(permission)
        return {role_id: frozenset(codes) for role_id, codes in grouped.items()}

    async def _insert_permissions(self, role_id: str, permissions: frozenset[str]) -> None:
        if not permissions:
            return
        rows = [{"role_id": role_id, "permission": code} for code in sorted(permissions)]
        await self._session.execute(insert(RolePermissionTable).values(rows))

    async def _replace_permissions(self, role_id: str, permissions: frozenset[str]) -> None:
        await self._session.execute(
            delete(RolePermissionTable)
            .where(RolePermissionTable.role_id == role_id)
            .execution_options(synchronize_session=False)
        )
        await self._insert_permissions(role_id, permissions)
