"""列表可见性在真实 PostgreSQL 上的执行结果：不同登录人看到的资源集合。

资源表用独立 MetaData 建成临时表（事务回滚时一起消失），授权写进真实的 resource_grant。
最后一组用例把 SQL 结果与 allowed_actions 逐行对照，保证列表与单个资源的判断一致。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable

import pytest
from sqlalchemy import Column, MetaData, String, Table, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.iam.authz import allowed_actions
from app.iam.permissions import (
    EVERYONE,
    Level,
    ResourceType,
    Subject,
    SubjectType,
    resource_actions,
)
from app.iam.principal import Principal
from app.iam.resources import ResourceRef
from app.iam.tables import ResourceGrantTable
from app.iam.visibility import visible_condition

pytestmark = pytest.mark.integration

KB = ResourceType.KNOWLEDGE_BASE
AGENT = ResourceType.AGENT
TOOL = ResourceType.TOOL

ME = "u_me"
OTHER = "u_other"
LEAF = "g_leaf"
ROOT = "g_root"  # LEAF 的上级部门
ELSEWHERE = "g_elsewhere"


def user(uid: str) -> Subject:
    return Subject(SubjectType.USER, uid)


def group(gid: str) -> Subject:
    return Subject(SubjectType.GROUP, gid)


_md = MetaData()
KB_PROBE = Table(
    "iam_visibility_kb_probe",
    _md,
    Column("id", String(64), primary_key=True),
    Column("owner_id", String(64), nullable=False),
    prefixes=["TEMPORARY"],
)
TOOL_PROBE = Table(
    "iam_visibility_tool_probe",
    _md,
    Column("id", String(64), primary_key=True),
    prefixes=["TEMPORARY"],
)

KB_OWNERS = {
    "kb_own": ME,
    "kb_user_view": OTHER,
    "kb_user_manage": OTHER,
    "kb_parent_dept_edit": OTHER,
    "kb_everyone_use": OTHER,
    "kb_elsewhere_dept": OTHER,
    "kb_agent_grant_only": OTHER,
    "kb_private": OTHER,
}
TOOL_IDS = ("tool_everyone", "tool_mine", "tool_none", "tool_stray_manage")

GRANTS: list[tuple[ResourceType, str, Subject, Level]] = [
    (KB, "kb_user_view", user(ME), Level.VIEW),
    (KB, "kb_user_manage", user(ME), Level.MANAGE),
    (KB, "kb_parent_dept_edit", group(ROOT), Level.EDIT),
    (KB, "kb_everyone_use", EVERYONE, Level.USE),
    (KB, "kb_elsewhere_dept", group(ELSEWHERE), Level.MANAGE),
    (AGENT, "kb_agent_grant_only", user(ME), Level.MANAGE),  # 同 id、别的类型：不能串
    (KB, "kb_private", user(OTHER), Level.MANAGE),
    (TOOL, "tool_everyone", EVERYONE, Level.USE),
    (TOOL, "tool_mine", user(ME), Level.USE),
    (TOOL, "tool_stray_manage", user(ME), Level.MANAGE),  # 非法的管理级行：只能当「使用」
]


def who(
    *codes: str, user_id: str = ME, groups: Iterable[str] = (LEAF, ROOT), **flags: bool
) -> Principal:
    """group_ids 与 StorePrincipalLoader 一致：直属部门加全部上级。"""
    return Principal(
        user_id=user_id,
        username=user_id,
        display_name=user_id,
        permissions=frozenset(codes),
        group_ids=frozenset(groups),
        **flags,
    )


MEMBER = who()
STRANGER = who(user_id="u_stranger", groups=())
KB_ADMIN = who("knowledge.manage_any", user_id="u_admin", groups=())
KB_READER = who("knowledge.read_any", user_id="u_reader", groups=())
SUPER = who(user_id="u_root", groups=(), is_super_admin=True)
ALL_KBS = set(KB_OWNERS)


@pytest.fixture
async def db(pg_session: AsyncSession) -> AsyncIterator[AsyncSession]:
    conn = await pg_session.connection()
    await conn.run_sync(_md.create_all)
    await pg_session.execute(
        insert(KB_PROBE), [{"id": rid, "owner_id": owner} for rid, owner in KB_OWNERS.items()]
    )
    await pg_session.execute(insert(TOOL_PROBE), [{"id": rid} for rid in TOOL_IDS])
    pg_session.add_all(
        [
            ResourceGrantTable(
                resource_type=rtype.value,
                resource_id=rid,
                subject_type=subject.type.value,
                subject_id=subject.id,
                level=int(level),
            )
            for rtype, rid, subject, level in GRANTS
        ]
    )
    await pg_session.flush()
    yield pg_session


async def visible_kbs(
    db: AsyncSession, principal: Principal, action: str | None = None
) -> set[str]:
    condition = visible_condition(
        principal,
        KB,
        id_column=KB_PROBE.c.id,
        owner_column=KB_PROBE.c.owner_id,
        action=action,
    )
    rows = await db.execute(select(KB_PROBE.c.id).where(condition))
    return set(rows.scalars())


async def visible_tools(
    db: AsyncSession, principal: Principal, action: str | None = None
) -> set[str]:
    condition = visible_condition(
        principal, TOOL, id_column=TOOL_PROBE.c.id, owner_column=None, action=action
    )
    rows = await db.execute(select(TOOL_PROBE.c.id).where(condition))
    return set(rows.scalars())


MEMBER_LIST = {"kb_own", "kb_user_view", "kb_user_manage", "kb_parent_dept_edit", "kb_everyone_use"}


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        pytest.param(None, MEMBER_LIST, id="admin-list"),
        pytest.param("view", MEMBER_LIST, id="view"),
        pytest.param(
            "use", {"kb_own", "kb_user_manage", "kb_parent_dept_edit", "kb_everyone_use"}, id="use"
        ),
        pytest.param("edit", {"kb_own", "kb_user_manage", "kb_parent_dept_edit"}, id="edit"),
        pytest.param("grant", {"kb_own", "kb_user_manage"}, id="grant"),
        pytest.param("transfer", {"kb_own"}, id="transfer"),
        pytest.param("delete", {"kb_own"}, id="delete"),
    ],
)
async def test_member_visibility_by_level(
    db: AsyncSession, action: str | None, expected: set[str]
) -> None:
    assert await visible_kbs(db, MEMBER, action) == expected


async def test_department_grant_needs_ancestors_in_group_ids(db: AsyncSession) -> None:
    only_leaf = who(groups=(LEAF,))
    assert "kb_parent_dept_edit" not in await visible_kbs(db, only_leaf)
    assert "kb_parent_dept_edit" in await visible_kbs(db, MEMBER)


async def test_stranger_sees_only_everyone_grants(db: AsyncSession) -> None:
    assert await visible_kbs(db, STRANGER) == {"kb_everyone_use"}
    assert await visible_kbs(db, STRANGER, "use") == {"kb_everyone_use"}
    assert await visible_kbs(db, STRANGER, "edit") == set()


async def test_manage_any_lists_all_but_cannot_view(db: AsyncSession) -> None:
    assert await visible_kbs(db, KB_ADMIN) == ALL_KBS
    assert await visible_kbs(db, KB_ADMIN, "delete") == ALL_KBS
    assert await visible_kbs(db, KB_ADMIN, "view") == {"kb_everyone_use"}


async def test_read_any_views_all_but_cannot_use(db: AsyncSession) -> None:
    assert await visible_kbs(db, KB_READER, "view") == ALL_KBS
    assert await visible_kbs(db, KB_READER, "use") == {"kb_everyone_use"}


async def test_super_admin_sees_everything(db: AsyncSession) -> None:
    assert await visible_kbs(db, SUPER) == ALL_KBS
    assert await visible_kbs(db, SUPER, "transfer") == ALL_KBS


async def test_ownerless_tools(db: AsyncSession) -> None:
    mine = {"tool_everyone", "tool_mine", "tool_stray_manage"}
    assert await visible_tools(db, MEMBER) == mine
    assert await visible_tools(db, MEMBER, "use") == mine
    assert await visible_tools(db, MEMBER, "grant") == set()
    assert await visible_tools(db, STRANGER) == {"tool_everyone"}
    assert await visible_tools(db, who("tool.manage"), "grant") == set(TOOL_IDS)


def _granted(principal: Principal, rtype: ResourceType, rid: str) -> Level | None:
    subjects = set(principal.subjects())
    levels = [lvl for t, r, s, lvl in GRANTS if t is rtype and r == rid and s in subjects]
    return max(levels, default=None)


def _expected_kbs(principal: Principal, action: str | None) -> set[str]:
    expected: set[str] = set()
    for rid, owner in KB_OWNERS.items():
        ref = ResourceRef(KB, rid, owner_id=owner)
        actions = allowed_actions(principal, ref, _granted(principal, KB, rid))
        if (action is None and actions) or action in actions:
            expected.add(rid)
    return expected


@pytest.mark.parametrize(
    "principal",
    [MEMBER, STRANGER, KB_ADMIN, KB_READER, SUPER, who("knowledge.manage_any")],
    ids=["member", "stranger", "manage-any", "read-any", "super", "member-manage-any"],
)
async def test_sql_matches_allowed_actions(db: AsyncSession, principal: Principal) -> None:
    for action in [None, *sorted(resource_actions(KB))]:
        visible = await visible_kbs(db, principal, action)
        assert visible == _expected_kbs(principal, action), action
