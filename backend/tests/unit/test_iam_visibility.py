"""列表可见性 SQL 的结构断言：用 PostgreSQL 方言编译，不连库。"""

from __future__ import annotations

from collections.abc import Iterable

import pytest
from sqlalchemy import Column, ColumnElement, MetaData, String, Table, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.iam.permissions import ResourceType, resource_actions
from app.iam.principal import Principal
from app.iam.tables import ResourceGrantTable
from app.iam.visibility import VisibleScope, visible_condition, visible_scope

pytestmark = pytest.mark.unit

KB = ResourceType.KNOWLEDGE_BASE
AGENT = ResourceType.AGENT
TOOL = ResourceType.TOOL
MODEL = ResourceType.MODEL

_md = MetaData()
KB_TABLE = Table(
    "kb_probe",
    _md,
    Column("id", String(64), primary_key=True),
    Column("owner_id", String(64), nullable=False),
)
TOOL_TABLE = Table("tool_probe", _md, Column("id", String(64), primary_key=True))

ALL_ROWS = "SELECT kb_probe.id FROM kb_probe WHERE true"
NO_ROWS = "SELECT tool_probe.id FROM tool_probe WHERE false"
OWNER_ONLY = "SELECT kb_probe.id FROM kb_probe WHERE kb_probe.owner_id = 'u_me'"
MEMBER_SUBJECTS = "(('user', 'u_me'), ('group', 'g_leaf'), ('group', 'g_root'), ('everyone', '*'))"


def who(*codes: str, groups: Iterable[str] = ("g_leaf", "g_root"), **flags: bool) -> Principal:
    return Principal(
        user_id="u_me",
        username="u_me",
        display_name="我",
        permissions=frozenset(codes),
        group_ids=frozenset(groups),
        **flags,
    )


def kb_where(principal: Principal, action: str | None = None) -> ColumnElement[bool]:
    return visible_condition(
        principal, KB, id_column=KB_TABLE.c.id, owner_column=KB_TABLE.c.owner_id, action=action
    )


def tool_where(
    principal: Principal, action: str | None = None, rtype: ResourceType = TOOL
) -> ColumnElement[bool]:
    return visible_condition(
        principal, rtype, id_column=TOOL_TABLE.c.id, owner_column=None, action=action
    )


def sql(condition: ColumnElement[bool], table: Table = KB_TABLE) -> str:
    stmt = select(table.c.id).where(condition)
    compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return " ".join(str(compiled).split())


# ---------------------------------------------------------------- 整类可见 → true()


@pytest.mark.parametrize("action", [None, *sorted(resource_actions(KB))])
def test_super_admin_sees_whole_type(action: str | None) -> None:
    assert sql(kb_where(who(is_super_admin=True), action)) == ALL_ROWS


@pytest.mark.parametrize(
    ("codes", "action"),
    [
        pytest.param(("knowledge.manage_any",), None, id="manage-any-admin-list"),
        pytest.param(("knowledge.manage_any",), "grant", id="manage-any-grant"),
        pytest.param(("knowledge.manage_any",), "transfer", id="manage-any-transfer"),
        pytest.param(("knowledge.manage_any",), "delete", id="manage-any-delete"),
        pytest.param(("knowledge.read_any",), None, id="read-any-admin-list"),
        pytest.param(("knowledge.read_any",), "view", id="read-any-view"),
    ],
)
def test_type_wide_permission_codes_see_whole_type(
    codes: tuple[str, ...], action: str | None
) -> None:
    assert sql(kb_where(who(*codes), action)) == ALL_ROWS


@pytest.mark.parametrize(
    ("code", "rtype", "action"),
    [
        ("tool.manage", TOOL, None),
        ("tool.manage", TOOL, "use"),
        ("tool.manage", TOOL, "grant"),
        ("model.manage", MODEL, None),
        ("model.manage", MODEL, "grant"),
    ],
)
def test_type_manage_sees_whole_type(code: str, rtype: ResourceType, action: str | None) -> None:
    where = sql(tool_where(who(code), action, rtype), TOOL_TABLE)
    assert where == "SELECT tool_probe.id FROM tool_probe WHERE true"


@pytest.mark.parametrize(
    ("codes", "action", "level"),
    [
        pytest.param(("knowledge.manage_any",), "view", 1, id="manage-any-cannot-view"),
        pytest.param(("knowledge.manage_any",), "edit", 3, id="manage-any-cannot-edit"),
        pytest.param(("knowledge.read_any",), "use", 2, id="read-any-cannot-use"),
        pytest.param(("knowledge.read_any",), "grant", 4, id="read-any-cannot-grant"),
        pytest.param(("agent.manage_any",), None, 1, id="other-type-manage-any"),
        pytest.param(("tool.manage",), None, 1, id="tool-manage-on-kb"),
    ],
)
def test_permission_codes_only_widen_their_own_actions(
    codes: tuple[str, ...], action: str | None, level: int
) -> None:
    where = sql(kb_where(who(*codes), action))
    assert "kb_probe.owner_id = 'u_me'" in where
    assert f"resource_grant_1.level >= {level}" in where


# ---------------------------------------------------------------- 普通用户：所有者 或 EXISTS 授权


def test_member_admin_list_structure() -> None:
    where = sql(kb_where(who()))
    assert where.startswith("SELECT kb_probe.id FROM kb_probe WHERE kb_probe.owner_id = 'u_me' OR")
    assert (
        "EXISTS (SELECT resource_grant_1.resource_id FROM resource_grant AS resource_grant_1"
        in (where)
    )
    assert "resource_grant_1.resource_type = 'knowledge_base'" in where
    # 子查询与外层资源 id 关联，外层表不进子查询的 FROM
    assert "resource_grant_1.resource_id = kb_probe.id" in where
    assert "FROM resource_grant AS resource_grant_1, kb_probe" not in where
    assert where.count(" FROM ") == len(["outer", "subquery"])
    # 管理列表：级别不低于该类最低可授级别（查看）
    assert "resource_grant_1.level >= 1" in where
    assert (
        f"(resource_grant_1.subject_type, resource_grant_1.subject_id) IN {MEMBER_SUBJECTS}"
        in where
    )


@pytest.mark.parametrize(("action", "level"), [("view", 1), ("use", 2), ("edit", 3), ("grant", 4)])
def test_action_sets_level_threshold(action: str, level: int) -> None:
    where = sql(kb_where(who(), action))
    assert "kb_probe.owner_id = 'u_me'" in where
    assert f"resource_grant_1.level >= {level}" in where


@pytest.mark.parametrize("action", ["transfer", "delete"])
def test_owner_level_actions_match_owner_only(action: str) -> None:
    assert sql(kb_where(who(), action)) == OWNER_ONLY


@pytest.mark.parametrize("action", ["transfer", "delete"])
def test_owner_level_actions_for_manage_any_are_whole_type(action: str) -> None:
    assert sql(kb_where(who("knowledge.manage_any"), action)) == ALL_ROWS


def test_agent_publish_needs_edit_level() -> None:
    where = visible_condition(
        who(),
        AGENT,
        id_column=KB_TABLE.c.id,
        owner_column=KB_TABLE.c.owner_id,
        action="publish",
    )
    rendered = sql(where)
    assert "resource_grant_1.resource_type = 'agent'" in rendered
    assert "resource_grant_1.level >= 3" in rendered


def test_department_inheritance_comes_from_principal_groups() -> None:
    lone = sql(kb_where(who(groups=())))
    assert "IN (('user', 'u_me'), ('everyone', '*'))" in lone
    nested = sql(kb_where(who(groups=("g_leaf", "g_root"))))
    assert "('group', 'g_leaf'), ('group', 'g_root')" in nested


# ---------------------------------------------------------------- 无所有者资源


@pytest.mark.parametrize(("rtype", "action"), [(TOOL, None), (TOOL, "use"), (MODEL, None)])
def test_ownerless_types_match_grants_only(rtype: ResourceType, action: str | None) -> None:
    where = sql(tool_where(who(), action, rtype), TOOL_TABLE)
    assert "owner" not in where
    assert f"resource_grant_1.resource_type = '{rtype.value}'" in where
    assert "resource_grant_1.resource_id = tool_probe.id" in where
    assert "resource_grant_1.level >= 2" in where  # 工具、模型最低可授「使用」


@pytest.mark.parametrize("rtype", [TOOL, MODEL])
def test_ownerless_grant_action_needs_type_manage(rtype: ResourceType) -> None:
    # 「授权」要求管理级，而授权行最多给到「使用」：普通用户一行也看不到
    assert sql(tool_where(who(), "grant", rtype), TOOL_TABLE) == NO_ROWS


# ---------------------------------------------------------------- 参数校验


@pytest.mark.parametrize(("rtype", "action"), [(KB, "publish"), (KB, "bogus"), (TOOL, "edit")])
def test_unknown_action_raises(rtype: ResourceType, action: str) -> None:
    owner = KB_TABLE.c.owner_id if rtype is KB else None
    with pytest.raises(ValueError, match=action):
        visible_condition(who(), rtype, id_column=KB_TABLE.c.id, owner_column=owner, action=action)


def test_unknown_action_raises_even_for_super_admin() -> None:
    with pytest.raises(ValueError):
        kb_where(who(is_super_admin=True), "bogus")


def test_owner_column_must_match_resource_type() -> None:
    with pytest.raises(ValueError, match="owner_column"):
        visible_condition(who(), TOOL, id_column=TOOL_TABLE.c.id, owner_column=KB_TABLE.c.owner_id)
    with pytest.raises(ValueError, match="owner_column"):
        visible_condition(who(), KB, id_column=KB_TABLE.c.id, owner_column=None)


# ---------------------------------------------------------------- 安全细节


def test_subquery_keeps_its_own_alias_when_outer_query_joins_grants() -> None:
    grants = ResourceGrantTable.__table__
    outer = select(KB_TABLE.c.id).select_from(
        KB_TABLE.join(grants, grants.c.resource_id == KB_TABLE.c.id)
    )
    stmt = outer.where(kb_where(who()))
    compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    rendered = " ".join(str(compiled).split())
    assert "FROM resource_grant AS resource_grant_1 WHERE" in rendered
    assert "resource_grant_1.level >= 1" in rendered


def test_values_are_bound_not_inlined() -> None:
    hostile = Principal(
        user_id="x' OR '1'='1",
        username="x",
        display_name="x",
        permissions=frozenset(),
        group_ids=frozenset({"g' OR 1=1 --"}),
    )
    compiled = select(KB_TABLE.c.id).where(kb_where(hostile)).compile(dialect=postgresql.dialect())
    assert "OR '1'='1" not in str(compiled)
    assert "1=1" not in str(compiled)
    assert "x' OR '1'='1" in compiled.params.values()


class _ProbeBase(DeclarativeBase):
    pass


class _KbOrm(_ProbeBase):
    __tablename__ = "kb_orm_probe"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64))


def test_orm_columns_work_as_inputs() -> None:
    condition = visible_condition(
        who(), KB, id_column=_KbOrm.id, owner_column=_KbOrm.owner_id, action="edit"
    )
    stmt = select(_KbOrm.id).where(condition)
    compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    rendered = " ".join(str(compiled).split())
    assert "kb_orm_probe.owner_id = 'u_me'" in rendered
    assert "resource_grant_1.resource_id = kb_orm_probe.id" in rendered
    assert "resource_grant_1.level >= 3" in rendered


# ---------------------------------------------------------------- VisibleScope


def test_visible_scope_cannot_be_built_directly() -> None:
    with pytest.raises(TypeError):
        VisibleScope(KB, None, who(is_super_admin=True), object())


def test_visible_scope_condition_matches_visible_condition() -> None:
    scope = visible_scope(who(), KB, action="edit")
    via_scope = scope.condition(KB, id_column=KB_TABLE.c.id, owner_column=KB_TABLE.c.owner_id)
    assert sql(via_scope) == sql(kb_where(who(), "edit"))
    assert scope.resource_type is KB
    assert scope.action == "edit"


def test_visible_scope_rejects_other_resource_type() -> None:
    scope = visible_scope(who(), AGENT)
    with pytest.raises(ValueError, match="agent"):
        scope.condition(KB, id_column=KB_TABLE.c.id, owner_column=KB_TABLE.c.owner_id)


def test_visible_scope_validates_action_up_front() -> None:
    with pytest.raises(ValueError):
        visible_scope(who(), KB, action="publish")


def test_visible_scope_repr_hides_principal() -> None:
    scope = visible_scope(who("knowledge.manage_any"), KB)
    assert "u_me" not in repr(scope)
    assert "manage_any" not in repr(scope)
