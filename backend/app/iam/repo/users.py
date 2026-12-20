"""用户存储：账号读写、软删除、筛选与键集翻页。

部门成员列表（list_group_members）也在这里：它就是带部门条件的用户列表，复用同一套筛选与翻页。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import (
    ColumnElement,
    RowMapping,
    Select,
    case,
    false,
    func,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.orm import InstrumentedAttribute

from app.core.pagination import capped_count, keyset_after
from app.core.utils.ids import new_prefixed_id
from app.iam.permissions import SubjectType
from app.iam.ports import (
    LoginLocked,
    LoginReserved,
    NewUser,
    Page,
    PageRequest,
    UserFilter,
    UserPatch,
    UserRecord,
    UserStatus,
)
from app.iam.repo._common import (
    BINARY_COLLATION,
    LIKE_ESCAPE,
    LOCAL_SOURCE,
    USER_ID_PREFIX,
    RepoBase,
    as_utc,
    as_utc_or_none,
    checked_patch,
    clean_query,
    cursor_time,
    guarded_write,
    like_pattern,
    unique,
    utcnow,
)
from app.iam.tables import (
    RoleBindingTable,
    UserGroupClosureTable,
    UserGroupMemberTable,
    UserTable,
)

USER_COLUMNS = (
    UserTable.id,
    UserTable.username,
    UserTable.display_name,
    UserTable.email,
    UserTable.status,
    UserTable.password_hash,
    UserTable.must_change_password,
    UserTable.failed_login_count,
    UserTable.locked_until,
    UserTable.last_login_at,
    UserTable.last_login_ip,
    UserTable.source,
    UserTable.created_at,
    UserTable.updated_at,
    UserTable.deleted_at,
)
NEWEST_FIRST = (UserTable.created_at.desc(), UserTable.id.desc())
USER_PATCH_FIELDS: frozenset[str] = UserPatch.__required_keys__ | UserPatch.__optional_keys__
# 用户列表与部门成员按用户名、姓名、邮箱匹配。选人只按用户名和姓名：选人结果不含邮箱，
# 按邮箱匹配会让只有 iam.directory.read 的人逐字符试出别人的邮箱
SEARCH_FIELDS = (UserTable.username, UserTable.display_name, UserTable.email)
PICKER_SEARCH_FIELDS = (UserTable.username, UserTable.display_name)


def user_record(row: RowMapping) -> UserRecord:
    return UserRecord(
        id=row["id"],
        username=row["username"],
        display_name=row["display_name"],
        email=row["email"],
        status=UserStatus(row["status"]),
        password_hash=row["password_hash"],
        must_change_password=row["must_change_password"],
        failed_login_count=row["failed_login_count"],
        locked_until=as_utc_or_none(row["locked_until"]),
        last_login_at=as_utc_or_none(row["last_login_at"]),
        last_login_ip=row["last_login_ip"],
        source=row["source"],
        created_at=as_utc(row["created_at"]),
        updated_at=as_utc(row["updated_at"]),
        deleted_at=as_utc_or_none(row["deleted_at"]),
    )


def text_matches(
    q: str, fields: Sequence[InstrumentedAttribute[str | None]] = SEARCH_FIELDS
) -> ColumnElement[bool]:
    pattern = like_pattern(q)
    return or_(*(column.ilike(pattern, escape=LIKE_ESCAPE) for column in fields))


def in_group(group_id: str, *, include_descendants: bool) -> ColumnElement[bool]:
    """直属成员；include_descendants 时经闭包表包含全部下级部门的成员（子查询天然去重）。"""
    members = select(UserGroupMemberTable.user_id)
    if include_descendants:
        groups = select(UserGroupClosureTable.descendant_id).where(
            UserGroupClosureTable.ancestor_id == group_id
        )
        members = members.where(UserGroupMemberTable.group_id.in_(groups))
    else:
        members = members.where(UserGroupMemberTable.group_id == group_id)
    return UserTable.id.in_(members)


def bound_to_role(role_id: str) -> ColumnElement[bool]:
    """直接绑定到用户的角色，不含经部门获得的。"""
    bound = select(RoleBindingTable.subject_id).where(
        RoleBindingTable.role_id == role_id,
        RoleBindingTable.subject_type == SubjectType.USER.value,
    )
    return UserTable.id.in_(bound)


def user_conditions(filters: UserFilter) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = [UserTable.deleted_at.is_(None)]
    q = clean_query(filters.q)
    if q is not None:
        conditions.append(text_matches(q))
    if filters.status is not None:
        conditions.append(UserTable.status == UserStatus(filters.status).value)
    if filters.group_id is not None:
        conditions.append(
            in_group(filters.group_id, include_descendants=filters.include_descendants)
        )
    if filters.role_id is not None:
        conditions.append(bound_to_role(filters.role_id))
    return conditions


def user_patch_values(patch: UserPatch) -> dict[str, object]:
    values = checked_patch(patch, USER_PATCH_FIELDS)
    if "status" in values:
        values["status"] = UserStatus(values["status"]).value
    return values


def login_attempt_reservation(
    user_id: str, *, max_failures: int, now: datetime, locked_until: datetime
) -> Select[bool, int, bool, str | None, str]:
    """占登录尝试名额的那一条语句，返回 (blocked, attempts, locks, password_hash, status)；
    用户不存在或已删除时没有行。

        WITH target AS (
            SELECT id, password_hash, status, coalesce(locked_until > :now, false) AS blocked,
                   failed_login_count + 1 AS attempts,
                   failed_login_count + 1 >= :max_failures AS locks
            FROM app_user WHERE id = :user_id AND deleted_at IS NULL
            FOR UPDATE),
        reserve AS (
            UPDATE app_user SET
                failed_login_count = CASE WHEN target.locks THEN 0 ELSE target.attempts END,
                locked_until = CASE WHEN target.locks THEN :locked_until ELSE locked_until END,
                updated_at = :updated_at
            FROM target WHERE app_user.id = target.id AND NOT target.blocked)
        SELECT blocked, attempts, locks, password_hash, status FROM target

    为什么并发安全：target 的 SELECT … FOR UPDATE 先拿行锁，同一用户的并发调用在这把锁上排队。
    READ COMMITTED 下，排在后面的语句等前一个事务提交后，不沿用语句开始时快照里的旧值，
    而是取这一行的最新提交版本重新检查 WHERE、重新算 blocked、attempts、locks（EvalPlanQual）；
    reserve 也作用在这个被锁住的最新版本上。所以每次都在上一次提交的结果上判断、+1：
    名额逐个发放，第 max_failures 个触发锁定后，排着队的调用看到的都是已锁定，一行不改。
    先在 Python 里读出计数再写回绝对值，或者 target 不加 FOR UPDATE，都没有这层保证。
    password_hash、status 也取自这个被锁住的最新版本（为什么要这样见 reserve_login_attempt）。

    target 只算一次，外层 SELECT 读到的就是 reserve 依据的那一行；数据修改型 CTE 不被引用
    也会执行完（add_cte 让它进入语句）。attempts 在 CTE 里算，锁定时（新行计数已清零）也能带回。
    """
    attempts = UserTable.failed_login_count + 1
    target = (
        select(
            UserTable.id,
            UserTable.password_hash,
            UserTable.status,
            func.coalesce(UserTable.locked_until > as_utc(now), false()).label("blocked"),
            attempts.label("attempts"),
            (attempts >= max_failures).label("locks"),
        )
        .where(UserTable.id == user_id, UserTable.deleted_at.is_(None))
        .with_for_update()
        .cte("target")
    )
    reserve = (
        update(UserTable)
        .where(UserTable.id == target.c.id, ~target.c.blocked)
        .values(
            failed_login_count=case((target.c.locks, 0), else_=target.c.attempts),
            locked_until=case((target.c.locks, as_utc(locked_until)), else_=UserTable.locked_until),
            updated_at=utcnow(),
        )
        .cte("reserve")
    )
    columns = target.c
    return select(
        columns.blocked, columns.attempts, columns.locks, columns.password_hash, columns.status
    ).add_cte(reserve)


class UserRepo(RepoBase):
    async def get_user(self, user_id: str) -> UserRecord | None:
        stmt = select(*USER_COLUMNS).where(UserTable.id == user_id, UserTable.deleted_at.is_(None))
        row = (await self._session.execute(stmt)).mappings().first()
        return user_record(row) if row is not None else None

    async def get_user_by_username(self, username: str) -> UserRecord | None:
        stmt = select(*USER_COLUMNS).where(
            UserTable.username == username, UserTable.deleted_at.is_(None)
        )
        row = (await self._session.execute(stmt)).mappings().first()
        return user_record(row) if row is not None else None

    async def list_users_by_ids(
        self, user_ids: Collection[str], *, include_deleted: bool = False
    ) -> list[UserRecord]:
        ids = unique(user_ids)
        if not ids:
            return []
        stmt = select(*USER_COLUMNS).where(UserTable.id.in_(ids))
        if not include_deleted:
            stmt = stmt.where(UserTable.deleted_at.is_(None))
        rows = (await self._session.execute(stmt.order_by(*NEWEST_FIRST))).mappings().all()
        return [user_record(row) for row in rows]

    async def list_users(self, filters: UserFilter, page: PageRequest) -> Page[UserRecord]:
        return await self._page_users(user_conditions(filters), page)

    async def list_group_members(
        self,
        group_id: str,
        *,
        include_descendants: bool,
        q: str | None,
        page: PageRequest,
    ) -> Page[UserRecord]:
        filters = UserFilter(group_id=group_id, include_descendants=include_descendants)
        conditions = user_conditions(filters)
        query = clean_query(q)
        if query is not None:
            # 成员结果不含邮箱，搜索也不按邮箱匹配：否则只有查看部门权限的人能借搜索逐字推出邮箱
            conditions.append(text_matches(query, PICKER_SEARCH_FIELDS))
        return await self._page_users(conditions, page)

    async def search_users(self, q: str, limit: int) -> list[UserRecord]:
        query = clean_query(q)
        if query is None or limit <= 0:
            return []
        stmt = (
            select(*USER_COLUMNS)
            .where(
                UserTable.deleted_at.is_(None),
                UserTable.status == UserStatus.ACTIVE.value,
                text_matches(query, PICKER_SEARCH_FIELDS),
            )
            .order_by(UserTable.username.collate(BINARY_COLLATION), UserTable.id)
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).mappings().all()
        return [user_record(row) for row in rows]

    async def _page_users(
        self, conditions: list[ColumnElement[bool]], page: PageRequest
    ) -> Page[UserRecord]:
        """按 created_at 倒序、id 倒序键集翻页；多取 1 条判断 has_more，total 不受游标影响。"""
        total, capped = await capped_count(
            self._session, select(UserTable.id).where(*conditions), self._total_cap
        )
        stmt = select(*USER_COLUMNS).where(*conditions)
        if page.after is not None:
            boundary = cursor_time(page.after)
            stmt = stmt.where(
                keyset_after(
                    UserTable.created_at.expression,
                    UserTable.id.expression,
                    boundary,
                    page.after.id,
                )
            )
        limit = max(page.limit, 0)
        stmt = stmt.order_by(*NEWEST_FIRST).limit(limit + 1)
        rows = (await self._session.execute(stmt)).mappings().all()
        return Page(
            items=[user_record(row) for row in rows[:limit]],
            has_more=len(rows) > limit,
            total=total,
            total_capped=capped,
        )

    async def create_user(self, data: NewUser) -> UserRecord:
        now = utcnow()
        stmt = (
            insert(UserTable)
            .values(
                id=new_prefixed_id(USER_ID_PREFIX),
                username=data.username,
                display_name=data.display_name,
                email=data.email,
                status=UserStatus.ACTIVE.value,
                password_hash=data.password_hash,
                must_change_password=data.must_change_password,
                failed_login_count=0,
                source=data.source or LOCAL_SOURCE,
                created_by=data.created_by,
                created_at=now,
                updated_at=now,
            )
            .returning(*USER_COLUMNS)
        )
        async with guarded_write(self._session):
            row = (await self._session.execute(stmt)).mappings().one()
        return user_record(row)

    async def update_user(self, user_id: str, patch: UserPatch) -> UserRecord | None:
        """已删除的用户视为不存在；空 patch 不写库，返回当前记录。"""
        values = user_patch_values(patch)
        if not values:
            return await self.get_user(user_id)
        stmt = (
            update(UserTable)
            .where(UserTable.id == user_id, UserTable.deleted_at.is_(None))
            .values(**values, updated_at=utcnow())
            .returning(*USER_COLUMNS)
            .execution_options(synchronize_session=False)
        )
        row = (await self._session.execute(stmt)).mappings().first()
        return user_record(row) if row is not None else None

    async def reserve_login_attempt(
        self, user_id: str, *, max_failures: int, now: datetime, locked_until: datetime
    ) -> LoginReserved | LoginLocked | None:
        """一条语句占名额（见 login_attempt_reservation）：锁定期内不改，已删除返回 None。

        返回的密码哈希和状态来自这条语句锁住的最新一行，行锁持有到调用方的事务提交。所以登录
        用它们校验时：改密、重置、停用若先提交，这里拿到的已是新值；若排在后面，它们的 UPDATE
        要等登录提交，而登录在提交前已建好会话。改密、重置都是先改这一行再吊销全部会话，
        会带上这个会话；停用另有每个请求重新检查账号状态兜底。
        """
        stmt = login_attempt_reservation(
            user_id, max_failures=max_failures, now=now, locked_until=locked_until
        )
        row = (await self._session.execute(stmt)).mappings().first()
        if row is None:
            return None
        if row["blocked"]:
            return LoginLocked()
        return LoginReserved(
            attempt=row["attempts"],
            locks=row["locks"],
            password_hash=row["password_hash"],
            status=UserStatus(row["status"]),
        )

    async def soft_delete_user(self, user_id: str, at: datetime) -> bool:
        """用户名唯一索引只覆盖未删除用户，软删除后同名账号可以重新创建。"""
        stmt = (
            update(UserTable)
            .where(UserTable.id == user_id, UserTable.deleted_at.is_(None))
            .values(deleted_at=as_utc(at), updated_at=utcnow())
            .returning(UserTable.id)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).first() is not None
