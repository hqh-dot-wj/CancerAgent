"""部门存储：部门树（闭包表）、成员关系与选人搜索。

闭包表 user_group_closure 存全部祖先-后代路径（depth=0 为自身）。新建、移动部门时
用 INSERT ... SELECT / 一条 DELETE 整体改写路径，语句数与树的深度、子树大小无关。
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import (
    Delete,
    Insert,
    RowMapping,
    and_,
    delete,
    func,
    insert,
    literal,
    select,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import aliased

from app.core.utils.ids import new_prefixed_id
from app.iam.ports import GroupPatch, GroupRecord, NewGroup
from app.iam.repo._common import (
    BINARY_COLLATION,
    GROUP_ID_PREFIX,
    LIKE_ESCAPE,
    LOCAL_SOURCE,
    RepoBase,
    as_utc,
    checked_patch,
    clean_query,
    guarded_write,
    like_pattern,
    take_xact_lock,
    unique,
    utcnow,
)
from app.iam.tables import (
    UserGroupClosureTable,
    UserGroupMemberTable,
    UserGroupTable,
    UserTable,
)

# 部门树结构写入（建部门、移动部门）用的事务级咨询锁键，取 ASCII "iam:tree" 的 8 个字节。
# 两个移动并发时，各自按旧快照改闭包表会互相漏掉对方的路径，甚至绕成环；串行后，
# 后一个看得到前一个已提交的路径，成环时闭包表主键冲突、整步回滚。
GROUP_TREE_LOCK_KEY = int.from_bytes(b"iam:tree", "big")

GROUP_COLUMNS = (
    UserGroupTable.id,
    UserGroupTable.name,
    UserGroupTable.parent_id,
    UserGroupTable.sort_order,
    UserGroupTable.source,
    UserGroupTable.created_at,
    UserGroupTable.updated_at,
)
GROUP_ORDER = (
    UserGroupTable.sort_order,
    UserGroupTable.name.collate(BINARY_COLLATION),
    UserGroupTable.id,
)
GROUP_PATCH_FIELDS: frozenset[str] = GroupPatch.__required_keys__ | GroupPatch.__optional_keys__
CLOSURE_FIELDS = ("ancestor_id", "descendant_id", "depth")
MEMBER_FIELDS = ("group_id", "user_id")


def group_record(row: RowMapping) -> GroupRecord:
    return GroupRecord(
        id=row["id"],
        name=row["name"],
        parent_id=row["parent_id"],
        sort_order=row["sort_order"],
        source=row["source"],
        created_at=as_utc(row["created_at"]),
        updated_at=as_utc(row["updated_at"]),
    )


def closure_self_path(group_id: str) -> Insert:
    return insert(UserGroupClosureTable).values(
        ancestor_id=group_id, descendant_id=group_id, depth=0
    )


def closure_inherit_paths(group_id: str, parent_id: str) -> Insert:
    """新部门继承上级的全部祖先路径（含上级自身），深度各加 1。"""
    closure = UserGroupClosureTable
    paths = select(closure.ancestor_id, literal(group_id), closure.depth + 1).where(
        closure.descendant_id == parent_id
    )
    return insert(closure).from_select(CLOSURE_FIELDS, paths)


def closure_detach_subtree(group_id: str) -> Delete:
    """删掉子树内各部门与子树外祖先之间的路径，子树内部的路径保留。"""
    closure = UserGroupClosureTable
    subtree = select(closure.descendant_id).where(closure.ancestor_id == group_id)
    return (
        delete(closure)
        .where(closure.descendant_id.in_(subtree), closure.ancestor_id.not_in(subtree))
        .execution_options(synchronize_session=False)
    )


def closure_attach_subtree(group_id: str, parent_id: str) -> Insert:
    """新上级的每个祖先（含自身）× 子树里的每个部门，深度 = 上段 + 下段 + 1。"""
    above = aliased(UserGroupClosureTable)
    below = aliased(UserGroupClosureTable)
    paths = (
        select(above.ancestor_id, below.descendant_id, above.depth + below.depth + 1)
        .select_from(above)
        .join(below, true())
        .where(above.descendant_id == parent_id, below.ancestor_id == group_id)
    )
    return insert(UserGroupClosureTable).from_select(CLOSURE_FIELDS, paths)


class GroupRepo(RepoBase):
    async def list_groups(self) -> list[GroupRecord]:
        stmt = select(*GROUP_COLUMNS).order_by(*GROUP_ORDER)
        rows = (await self._session.execute(stmt)).mappings().all()
        return [group_record(row) for row in rows]

    async def list_groups_by_ids(self, group_ids: Collection[str]) -> list[GroupRecord]:
        ids = unique(group_ids)
        if not ids:
            return []
        stmt = select(*GROUP_COLUMNS).where(UserGroupTable.id.in_(ids)).order_by(*GROUP_ORDER)
        rows = (await self._session.execute(stmt)).mappings().all()
        return [group_record(row) for row in rows]

    async def get_group(self, group_id: str) -> GroupRecord | None:
        stmt = select(*GROUP_COLUMNS).where(UserGroupTable.id == group_id)
        row = (await self._session.execute(stmt)).mappings().first()
        return group_record(row) if row is not None else None

    async def create_group(self, data: NewGroup) -> GroupRecord:
        """部门行 → 自身路径 → 继承上级路径，按外键依赖顺序执行；任一步失败整体回滚到保存点。"""
        now = utcnow()
        group_id = new_prefixed_id(GROUP_ID_PREFIX)
        stmt = (
            insert(UserGroupTable)
            .values(
                id=group_id,
                name=data.name,
                parent_id=data.parent_id,
                sort_order=data.sort_order,
                source=LOCAL_SOURCE,
                created_at=now,
                updated_at=now,
            )
            .returning(*GROUP_COLUMNS)
        )
        await take_xact_lock(self._session, GROUP_TREE_LOCK_KEY)
        async with guarded_write(self._session):
            row = (await self._session.execute(stmt)).mappings().one()
            await self._session.execute(closure_self_path(group_id))
            if data.parent_id is not None:
                await self._session.execute(closure_inherit_paths(group_id, data.parent_id))
        return group_record(row)

    async def update_group(self, group_id: str, patch: GroupPatch) -> GroupRecord | None:
        values = checked_patch(patch, GROUP_PATCH_FIELDS)
        if not values:
            return await self.get_group(group_id)
        stmt = (
            update(UserGroupTable)
            .where(UserGroupTable.id == group_id)
            .values(**values, updated_at=utcnow())
            .returning(*GROUP_COLUMNS)
            .execution_options(synchronize_session=False)
        )
        async with guarded_write(self._session):
            row = (await self._session.execute(stmt)).mappings().first()
        return group_record(row) if row is not None else None

    async def move_group(self, group_id: str, new_parent_id: str | None) -> GroupRecord | None:
        """改上级并重建整棵子树的闭包路径；移到新上级下重名时抛 DuplicateError（路径不变）。

        移到自己或下级下面时闭包表主键冲突，抛 IntegrityError。调用方应先用
        list_descendant_group_ids(for_update=True) 在同一把锁内检查，返回 GROUP_CYCLE。
        """
        await take_xact_lock(self._session, GROUP_TREE_LOCK_KEY)
        current = await self.get_group(group_id)
        if current is None or current.parent_id == new_parent_id:
            return current
        stmt = (
            update(UserGroupTable)
            .where(UserGroupTable.id == group_id)
            .values(parent_id=new_parent_id, updated_at=utcnow())
            .returning(*GROUP_COLUMNS)
            .execution_options(synchronize_session=False)
        )
        async with guarded_write(self._session):
            row = (await self._session.execute(stmt)).mappings().one()
            await self._session.execute(closure_detach_subtree(group_id))
            if new_parent_id is not None:
                await self._session.execute(closure_attach_subtree(group_id, new_parent_id))
        return group_record(row)

    async def delete_group(self, group_id: str) -> bool:
        """闭包路径与成员关系随外键级联删除；有下级部门时外键拒绝（调用方应先检查）。"""
        stmt = (
            delete(UserGroupTable)
            .where(UserGroupTable.id == group_id)
            .returning(UserGroupTable.id)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).first() is not None

    async def list_descendant_group_ids(
        self, group_id: str, *, for_update: bool = False
    ) -> frozenset[str]:
        """for_update 时先取部门树咨询锁：移动前在锁内判断成环，读到的是已提交的最新树。"""
        if for_update:
            await take_xact_lock(self._session, GROUP_TREE_LOCK_KEY)
        stmt = select(UserGroupClosureTable.descendant_id).where(
            UserGroupClosureTable.ancestor_id == group_id
        )
        return frozenset((await self._session.execute(stmt)).scalars().all())

    async def list_ancestor_group_ids(self, group_ids: Collection[str]) -> frozenset[str]:
        ids = unique(group_ids)
        if not ids:
            return frozenset()
        stmt = select(UserGroupClosureTable.ancestor_id).where(
            UserGroupClosureTable.descendant_id.in_(ids)
        )
        return frozenset((await self._session.execute(stmt)).scalars().all())

    async def count_child_groups(self, group_id: str) -> int:
        stmt = (
            select(func.count())
            .select_from(UserGroupTable)
            .where(UserGroupTable.parent_id == group_id)
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def count_members_by_group(self) -> dict[str, int]:
        """每个部门都有键（没有成员为 0）；已删除用户不计。"""
        stmt = (
            select(UserGroupTable.id, func.count(UserTable.id))
            .select_from(UserGroupTable)
            .outerjoin(UserGroupMemberTable, UserGroupMemberTable.group_id == UserGroupTable.id)
            .outerjoin(
                UserTable,
                and_(UserTable.id == UserGroupMemberTable.user_id, UserTable.deleted_at.is_(None)),
            )
            .group_by(UserGroupTable.id)
        )
        rows = (await self._session.execute(stmt)).all()
        return {group_id: int(count) for group_id, count in rows}

    async def add_group_members(self, group_id: str, user_ids: Collection[str]) -> int:
        """已在部门里的、不存在或已删除的用户、不存在的部门都忽略，返回新增人数。"""
        ids = unique(user_ids)
        if not ids:
            return 0
        group_exists = select(UserGroupTable.id).where(UserGroupTable.id == group_id).exists()
        candidates = select(literal(group_id), UserTable.id).where(
            UserTable.id.in_(ids), UserTable.deleted_at.is_(None), group_exists
        )
        stmt = (
            pg_insert(UserGroupMemberTable)
            .from_select(MEMBER_FIELDS, candidates)
            .on_conflict_do_nothing()
            .returning(UserGroupMemberTable.user_id)
        )
        return len((await self._session.execute(stmt)).all())

    async def remove_group_member(self, group_id: str, user_id: str) -> bool:
        stmt = (
            delete(UserGroupMemberTable)
            .where(
                UserGroupMemberTable.group_id == group_id, UserGroupMemberTable.user_id == user_id
            )
            .returning(UserGroupMemberTable.user_id)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).first() is not None

    async def list_user_group_ids(self, user_id: str) -> frozenset[str]:
        stmt = select(UserGroupMemberTable.group_id).where(UserGroupMemberTable.user_id == user_id)
        return frozenset((await self._session.execute(stmt)).scalars().all())

    async def list_groups_for_users(
        self, user_ids: Collection[str]
    ) -> dict[str, list[GroupRecord]]:
        """请求的每个用户都有键（没有部门为空列表），部门按 sort_order、name 排序。"""
        ids = unique(user_ids)
        if not ids:
            return {}
        stmt = (
            select(UserGroupMemberTable.user_id, *GROUP_COLUMNS)
            .join(UserGroupTable, UserGroupTable.id == UserGroupMemberTable.group_id)
            .where(UserGroupMemberTable.user_id.in_(ids))
            .order_by(*GROUP_ORDER)
        )
        rows = (await self._session.execute(stmt)).mappings().all()
        result: dict[str, list[GroupRecord]] = {user_id: [] for user_id in ids}
        for row in rows:
            result[row["user_id"]].append(group_record(row))
        return result

    async def set_user_groups(self, user_id: str, group_ids: Collection[str]) -> None:
        """整体替换直属部门；不存在的部门忽略，用户不存在或已删除时只做移除。"""
        wanted = unique(group_ids)
        await self._session.execute(
            delete(UserGroupMemberTable)
            .where(
                UserGroupMemberTable.user_id == user_id,
                UserGroupMemberTable.group_id.not_in(wanted),
            )
            .execution_options(synchronize_session=False)
        )
        if not wanted:
            return
        user_alive = (
            select(UserTable.id)
            .where(UserTable.id == user_id, UserTable.deleted_at.is_(None))
            .exists()
        )
        candidates = select(UserGroupTable.id, literal(user_id)).where(
            UserGroupTable.id.in_(wanted), user_alive
        )
        await self._session.execute(
            pg_insert(UserGroupMemberTable)
            .from_select(MEMBER_FIELDS, candidates)
            .on_conflict_do_nothing()
        )

    async def remove_user_from_all_groups(self, user_id: str) -> int:
        stmt = (
            delete(UserGroupMemberTable)
            .where(UserGroupMemberTable.user_id == user_id)
            .returning(UserGroupMemberTable.group_id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.execute(stmt)).all())

    async def search_groups(self, q: str, limit: int) -> list[GroupRecord]:
        query = clean_query(q)
        if query is None or limit <= 0:
            return []
        stmt = (
            select(*GROUP_COLUMNS)
            .where(UserGroupTable.name.ilike(like_pattern(query), escape=LIKE_ESCAPE))
            .order_by(*GROUP_ORDER)
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).mappings().all()
        return [group_record(row) for row in rows]
