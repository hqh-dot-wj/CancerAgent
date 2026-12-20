"""资源动作与授权修改规则的矩阵测试（纯函数，不连库）。

granted 用 granted_for() 按 GrantStore.list_max_grant_levels 的语义算：
本人、所在部门（principal.group_ids 已含上级）、全员三类主体里的最高级别。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import cast

import pytest

from app.iam.authz import (
    allowed_actions,
    can_remove_grant,
    can_set_grant,
    effective_level,
    grantable_levels,
    is_full_granter,
    type_wide_actions,
)
from app.iam.permissions import (
    EVERYONE,
    GRANTABLE_LEVELS,
    Level,
    ResourceType,
    Subject,
    SubjectType,
    resource_actions,
)
from app.iam.ports import GrantRecord
from app.iam.principal import Principal
from app.iam.resources import ResourceRef

pytestmark = pytest.mark.unit

KB = ResourceType.KNOWLEDGE_BASE
AGENT = ResourceType.AGENT
TOOL = ResourceType.TOOL
MODEL = ResourceType.MODEL

ME = "u_me"
OTHER = "u_other"
PEER = "u_peer"
LEAF = "g_leaf"
ROOT = "g_root"  # LEAF 的上级部门
ELSEWHERE = "g_elsewhere"
NOW = datetime(2026, 12, 20, tzinfo=UTC)

VIEW, USE, EDIT, MANAGE, OWNER = Level.VIEW, Level.USE, Level.EDIT, Level.MANAGE, Level.OWNER
KB_ALL = resource_actions(KB)
AGENT_ALL = resource_actions(AGENT)
TOOL_ALL = resource_actions(TOOL)
MODEL_ALL = resource_actions(MODEL)
ALL_FOUR = (VIEW, USE, EDIT, MANAGE)
BELOW_MANAGE = (VIEW, USE, EDIT)


def who(*codes: str, groups: Iterable[str] = (LEAF, ROOT), super_admin: bool = False) -> Principal:
    """group_ids 与 StorePrincipalLoader 一致：直属部门加全部上级。"""
    return Principal(
        user_id=ME,
        username=ME,
        display_name="我",
        permissions=frozenset(codes),
        group_ids=frozenset(groups),
        is_super_admin=super_admin,
    )


def res(rtype: ResourceType, owner: str | None = OTHER, rid: str = "res_1") -> ResourceRef:
    return ResourceRef(rtype, rid, owner_id=owner, name="测试资源")


def user(uid: str) -> Subject:
    return Subject(SubjectType.USER, uid)


def group(gid: str) -> Subject:
    return Subject(SubjectType.GROUP, gid)


def granted_for(principal: Principal, grants: Mapping[Subject, Level]) -> Level | None:
    subjects = set(principal.subjects())
    return max((lvl for subject, lvl in grants.items() if subject in subjects), default=None)


def row(
    subject: Subject, level: Level, rtype: ResourceType = KB, rid: str = "res_1"
) -> GrantRecord:
    return GrantRecord(
        resource_type=rtype,
        resource_id=rid,
        subject=subject,
        level=level,
        granted_by=OTHER,
        granted_at=NOW,
    )


# ---------------------------------------------------------------- allowed_actions

ACTION_CASES = [
    # 所有者与四个级别
    pytest.param(who(), res(KB, owner=ME), {}, KB_ALL, id="kb-owner"),
    pytest.param(who(), res(KB), {user(ME): VIEW}, {"view"}, id="kb-view"),
    pytest.param(who(), res(KB), {user(ME): USE}, {"view", "use"}, id="kb-use"),
    pytest.param(who(), res(KB), {user(ME): EDIT}, {"view", "use", "edit"}, id="kb-edit"),
    pytest.param(
        who(), res(KB), {user(ME): MANAGE}, {"view", "use", "edit", "grant"}, id="kb-manage"
    ),
    pytest.param(who(), res(KB, owner=ME), {user(ME): VIEW}, KB_ALL, id="kb-owner-beats-grant"),
    pytest.param(who(), res(AGENT, owner=ME), {}, AGENT_ALL, id="agent-owner"),
    pytest.param(who(), res(AGENT), {user(ME): VIEW}, {"view"}, id="agent-view"),
    pytest.param(who(), res(AGENT), {user(ME): USE}, {"view", "use"}, id="agent-use"),
    pytest.param(
        who(), res(AGENT), {user(ME): EDIT}, {"view", "use", "edit", "publish"}, id="agent-edit"
    ),
    pytest.param(
        who(),
        res(AGENT),
        {user(ME): MANAGE},
        {"view", "use", "edit", "publish", "grant", "api_key", "logs"},
        id="agent-manage",
    ),
    # 无任何关系
    pytest.param(who(), res(KB), {}, set(), id="kb-no-relation"),
    pytest.param(who(), res(KB), {user(PEER): MANAGE}, set(), id="kb-someone-elses-grant"),
    pytest.param(who(), res(KB), {group(ELSEWHERE): MANAGE}, set(), id="kb-unrelated-group"),
    # 全员
    pytest.param(who(), res(KB), {EVERYONE: VIEW}, {"view"}, id="kb-everyone"),
    pytest.param(
        who(groups=()), res(KB), {EVERYONE: USE}, {"view", "use"}, id="kb-everyone-no-dept"
    ),
    # 部门继承：授给上级部门 ROOT，LEAF 的成员同样拥有
    pytest.param(who(), res(KB), {group(LEAF): EDIT}, {"view", "use", "edit"}, id="kb-own-dept"),
    pytest.param(who(), res(KB), {group(ROOT): USE}, {"view", "use"}, id="kb-parent-dept"),
    pytest.param(
        who(groups=(LEAF,)), res(KB), {group(ROOT): USE}, set(), id="kb-parent-not-loaded"
    ),
    pytest.param(
        who(),
        res(KB),
        {user(ME): VIEW, group(ROOT): EDIT, EVERYONE: USE},
        {"view", "use", "edit"},
        id="kb-highest-subject-wins",
    ),
    # manage_any 能管不能看；read_any 只给查看
    pytest.param(
        who("knowledge.manage_any"), res(KB), {}, {"grant", "transfer", "delete"}, id="kb-mgr-any"
    ),
    pytest.param(
        who("knowledge.manage_any"),
        res(KB),
        {user(ME): VIEW},
        {"view", "grant", "transfer", "delete"},
        id="kb-mgr-any-plus-view",
    ),
    pytest.param(who("knowledge.read_any"), res(KB), {}, {"view"}, id="kb-read-any"),
    pytest.param(
        who("knowledge.read_any"),
        res(KB),
        {user(ME): EDIT},
        {"view", "use", "edit"},
        id="kb-read-any-plus-edit",
    ),
    pytest.param(
        who("knowledge.manage_any", "knowledge.read_any"),
        res(KB),
        {},
        {"view", "grant", "transfer", "delete"},
        id="kb-mgr-any-and-read-any",
    ),
    pytest.param(
        who("agent.manage_any"), res(AGENT), {}, {"grant", "transfer", "delete"}, id="agent-ma"
    ),
    pytest.param(who("agent.read_any"), res(AGENT), {}, {"view"}, id="agent-read-any"),
    pytest.param(who("agent.manage_any"), res(KB), {}, set(), id="kb-other-type-manage-any"),
    pytest.param(who("knowledge.read_any"), res(AGENT), {}, set(), id="agent-other-type-read"),
    pytest.param(who("knowledge.create", "tool.read"), res(KB), {}, set(), id="kb-feature-only"),
    # tool / model：无所有者，type_manage 给全部动作
    pytest.param(who("tool.manage"), res(TOOL, owner=None), {}, TOOL_ALL, id="tool-manage"),
    pytest.param(who(), res(TOOL, owner=None), {EVERYONE: USE}, {"use"}, id="tool-everyone-use"),
    pytest.param(who(), res(TOOL, owner=None), {}, set(), id="tool-no-relation"),
    pytest.param(who("model.manage"), res(TOOL, owner=None), {}, set(), id="tool-model-manage"),
    pytest.param(who("tool.read"), res(TOOL, owner=None), {}, set(), id="tool-read-is-feature"),
    pytest.param(who("model.manage"), res(MODEL, owner=None), {}, MODEL_ALL, id="model-manage"),
    pytest.param(who(), res(MODEL, owner=None), {group(ROOT): USE}, {"use"}, id="model-parent"),
    pytest.param(
        who("knowledge.manage_any"), res(TOOL, owner=None), {}, set(), id="tool-kb-manage-any"
    ),
    # 超级管理员
    pytest.param(who(super_admin=True), res(KB), {}, KB_ALL, id="super-kb"),
    pytest.param(who(super_admin=True), res(AGENT), {}, AGENT_ALL, id="super-agent"),
    pytest.param(who(super_admin=True), res(TOOL, owner=None), {}, TOOL_ALL, id="super-tool"),
    pytest.param(who(super_admin=True), res(MODEL, owner=None), {}, MODEL_ALL, id="super-model"),
    # 脏数据不放大权限：授权行到不了所有者动作，无所有者资源不认 owner_id
    pytest.param(who(), res(TOOL, owner=None), {user(ME): MANAGE}, {"use"}, id="tool-stray-mgr"),
    pytest.param(who(), res(TOOL, owner=None), {user(ME): VIEW}, set(), id="tool-stray-view"),
    pytest.param(
        who(), res(KB), {user(ME): OWNER}, {"view", "use", "edit", "grant"}, id="kb-stray-owner"
    ),
    pytest.param(who(), res(TOOL, owner=ME), {}, set(), id="tool-owner-id-ignored"),
]


@pytest.mark.parametrize(("principal", "ref", "grants", "expected"), ACTION_CASES)
def test_allowed_actions_matrix(
    principal: Principal,
    ref: ResourceRef,
    grants: Mapping[Subject, Level],
    expected: Iterable[str],
) -> None:
    assert allowed_actions(principal, ref, granted_for(principal, grants)) == frozenset(expected)


@pytest.mark.parametrize("rtype", list(ResourceType))
@pytest.mark.parametrize("granted", [None, *Level])
@pytest.mark.parametrize(
    "codes",
    [
        (),
        ("knowledge.manage_any", "agent.manage_any"),
        ("knowledge.read_any", "agent.read_any"),
        ("tool.manage", "model.manage"),
    ],
)
def test_actions_never_leave_the_type_catalog(
    rtype: ResourceType, granted: Level | None, codes: tuple[str, ...]
) -> None:
    for owner in (ME, OTHER, None):
        actions = allowed_actions(who(*codes), res(rtype, owner=owner), granted)
        assert actions <= resource_actions(rtype)


@pytest.mark.parametrize("rtype", [KB, AGENT])
@pytest.mark.parametrize("granted", list(Level))
def test_grant_rows_never_reach_owner_actions(rtype: ResourceType, granted: Level) -> None:
    actions = allowed_actions(who(), res(rtype), granted)
    assert not actions & {"transfer", "delete"}


@pytest.mark.parametrize(
    ("rtype", "code"), [(KB, "knowledge.manage_any"), (AGENT, "agent.manage_any")]
)
def test_manage_any_never_shows_content(rtype: ResourceType, code: str) -> None:
    actions = allowed_actions(who(code), res(rtype), None)
    assert "view" not in actions
    assert actions == {"grant", "transfer", "delete"}


# ---------------------------------------------------------------- effective_level / 整类动作


@pytest.mark.parametrize(
    ("ref", "granted", "expected"),
    [
        pytest.param(res(KB, owner=ME), None, OWNER, id="owner"),
        pytest.param(res(KB, owner=ME), VIEW, OWNER, id="owner-with-grant"),
        pytest.param(res(KB), None, None, id="none"),
        pytest.param(res(KB), EDIT, EDIT, id="grant"),
        pytest.param(res(KB), OWNER, MANAGE, id="kb-clamped-to-manage"),
        pytest.param(res(TOOL, owner=None), MANAGE, USE, id="tool-clamped-to-use"),
        pytest.param(res(TOOL, owner=ME), None, None, id="tool-owner-ignored"),
    ],
)
def test_effective_level(ref: ResourceRef, granted: Level | None, expected: Level | None) -> None:
    assert effective_level(who(), ref, granted) == expected


def test_effective_level_normalizes_plain_int() -> None:
    # SQL 存储若直接返回整数，结果仍是 Level 枚举
    level = effective_level(who(), res(KB), cast(Level, int(EDIT)))
    assert level is EDIT


@pytest.mark.parametrize(
    ("principal", "rtype", "expected"),
    [
        pytest.param(who(super_admin=True), KB, KB_ALL, id="super"),
        pytest.param(who("knowledge.manage_any"), KB, {"grant", "transfer", "delete"}, id="ma"),
        pytest.param(who("knowledge.read_any"), KB, {"view"}, id="read-any"),
        pytest.param(who("tool.manage"), TOOL, TOOL_ALL, id="tool-manage"),
        pytest.param(who("tool.manage"), MODEL, set(), id="tool-manage-on-model"),
        pytest.param(who("knowledge.create"), KB, set(), id="feature-only"),
        pytest.param(who(), AGENT, set(), id="member"),
    ],
)
def test_type_wide_actions(
    principal: Principal, rtype: ResourceType, expected: Iterable[str]
) -> None:
    assert type_wide_actions(principal, rtype) == frozenset(expected)


# ---------------------------------------------------------------- 完全授权人 / 可授级别


@pytest.mark.parametrize(
    ("principal", "ref", "expected"),
    [
        pytest.param(who(super_admin=True), res(KB), True, id="super"),
        pytest.param(who(), res(KB, owner=ME), True, id="owner"),
        pytest.param(who("knowledge.manage_any"), res(KB), True, id="kb-manage-any"),
        pytest.param(who("agent.manage_any"), res(KB), False, id="other-type-manage-any"),
        pytest.param(who("tool.manage"), res(TOOL, owner=None), True, id="tool-manage"),
        pytest.param(who("model.manage"), res(TOOL, owner=None), False, id="other-type-manage"),
        pytest.param(who("knowledge.read_any"), res(KB), False, id="read-any"),
        pytest.param(who(), res(KB), False, id="member"),
        pytest.param(who(), res(TOOL, owner=ME), False, id="ownerless-owner-id"),
    ],
)
def test_is_full_granter(principal: Principal, ref: ResourceRef, expected: bool) -> None:
    assert is_full_granter(principal, ref) is expected


GRANTABLE_CASES = [
    pytest.param(who(), res(KB, owner=ME), {}, ALL_FOUR, id="kb-owner"),
    pytest.param(who(), res(AGENT, owner=ME), {}, ALL_FOUR, id="agent-owner"),
    pytest.param(who(super_admin=True), res(KB), {}, ALL_FOUR, id="super-kb"),
    pytest.param(who(super_admin=True), res(TOOL, owner=None), {}, (USE,), id="super-tool"),
    pytest.param(who("knowledge.manage_any"), res(KB), {}, ALL_FOUR, id="kb-manage-any"),
    pytest.param(who("tool.manage"), res(TOOL, owner=None), {}, (USE,), id="tool-manage"),
    pytest.param(who("model.manage"), res(MODEL, owner=None), {}, (USE,), id="model-manage"),
    pytest.param(who(), res(KB), {user(ME): MANAGE}, BELOW_MANAGE, id="kb-manager"),
    pytest.param(who(), res(AGENT), {user(ME): MANAGE}, BELOW_MANAGE, id="agent-manager"),
    pytest.param(who(), res(KB), {group(ROOT): MANAGE}, BELOW_MANAGE, id="kb-manager-via-dept"),
    pytest.param(who(), res(KB), {EVERYONE: MANAGE}, BELOW_MANAGE, id="kb-manager-via-all"),
    pytest.param(
        who("knowledge.read_any"), res(KB), {user(ME): MANAGE}, BELOW_MANAGE, id="kb-ra-manager"
    ),
    pytest.param(who(), res(KB), {user(ME): EDIT}, (), id="kb-editor"),
    pytest.param(who(), res(KB), {user(ME): VIEW}, (), id="kb-viewer"),
    pytest.param(who(), res(KB), {}, (), id="kb-stranger"),
    pytest.param(who("knowledge.read_any"), res(KB), {}, (), id="kb-read-any"),
    pytest.param(who(), res(TOOL, owner=None), {user(ME): USE}, (), id="tool-user"),
    pytest.param(who(), res(TOOL, owner=None), {user(ME): MANAGE}, (), id="tool-stray-manager"),
]


@pytest.mark.parametrize(("principal", "ref", "grants", "expected"), GRANTABLE_CASES)
def test_grantable_levels(
    principal: Principal,
    ref: ResourceRef,
    grants: Mapping[Subject, Level],
    expected: tuple[Level, ...],
) -> None:
    levels = grantable_levels(principal, ref, granted_for(principal, grants))
    assert levels == expected
    assert set(levels) <= set(GRANTABLE_LEVELS[ref.resource_type])


# ---------------------------------------------------------------- can_set_grant / can_remove_grant

OWNER_KB = res(KB, owner=ME)
MANAGER = {user(ME): MANAGE}
MANAGER_VIA_DEPT = {group(ROOT): MANAGE}

SET_CASES = [
    # 完全授权人：可授全部可授级别，可改任何一行
    pytest.param(who(), OWNER_KB, {}, None, MANAGE, True, id="owner-new-manage"),
    pytest.param(who(), OWNER_KB, {}, row(user(PEER), MANAGE), EDIT, True, id="owner-edit-mgr"),
    pytest.param(who(), OWNER_KB, {}, None, OWNER, False, id="owner-cannot-grant-owner"),
    pytest.param(who("knowledge.manage_any"), res(KB), {}, None, MANAGE, True, id="ma-new-mgr"),
    pytest.param(
        who("knowledge.manage_any"), res(KB), {}, row(group(LEAF), MANAGE), VIEW, True, id="ma-mgr"
    ),
    pytest.param(who(super_admin=True), res(KB), {}, None, MANAGE, True, id="super-new-manage"),
    # 非所有者的「管理」级被授权人
    pytest.param(who(), res(KB), MANAGER, None, EDIT, True, id="mgr-new-edit"),
    pytest.param(who(), res(KB), MANAGER, None, MANAGE, False, id="mgr-new-manage"),
    pytest.param(who(), res(KB), MANAGER, row(user(PEER), EDIT), VIEW, True, id="mgr-lower-edit"),
    pytest.param(who(), res(KB), MANAGER, row(user(PEER), VIEW), EDIT, True, id="mgr-raise-view"),
    pytest.param(
        who(), res(KB), MANAGER, row(user(PEER), MANAGE), EDIT, False, id="mgr-other-manage"
    ),
    pytest.param(
        who(), res(KB), MANAGER, row(group(LEAF), MANAGE), USE, False, id="mgr-dept-manage"
    ),
    pytest.param(who(), res(KB), MANAGER, row(EVERYONE, MANAGE), VIEW, False, id="mgr-all-mgr"),
    pytest.param(who(), res(KB), MANAGER, row(user(ME), MANAGE), EDIT, True, id="mgr-own-lower"),
    pytest.param(
        who(), res(KB), MANAGER_VIA_DEPT, row(group(ROOT), MANAGE), EDIT, False, id="mgr-src-row"
    ),
    pytest.param(who(), res(AGENT), MANAGER, None, EDIT, True, id="agent-mgr-new-edit"),
    pytest.param(who(), res(AGENT), MANAGER, None, MANAGE, False, id="agent-mgr-new-manage"),
    # 没有 grant 动作
    pytest.param(who(), res(KB), {user(ME): EDIT}, None, VIEW, False, id="editor"),
    pytest.param(who(), res(KB), {}, None, VIEW, False, id="stranger"),
    pytest.param(who("knowledge.read_any"), res(KB), {}, None, VIEW, False, id="read-any"),
    # 授权行必须属于这个资源
    pytest.param(
        who(), OWNER_KB, {}, row(user(PEER), VIEW, rid="res_2"), EDIT, False, id="other-res-row"
    ),
    pytest.param(
        who(), OWNER_KB, {}, row(user(PEER), VIEW, rtype=AGENT), EDIT, False, id="other-type-row"
    ),
    # tool / model 只开放「使用」
    pytest.param(who("tool.manage"), res(TOOL, owner=None), {}, None, USE, True, id="tool-use"),
    pytest.param(who("tool.manage"), res(TOOL, owner=None), {}, None, VIEW, False, id="tool-view"),
    pytest.param(
        who(super_admin=True), res(TOOL, owner=None), {}, None, MANAGE, False, id="tool-manage"
    ),
]


@pytest.mark.parametrize(
    ("principal", "ref", "grants", "existing", "new_level", "expected"), SET_CASES
)
def test_can_set_grant(
    principal: Principal,
    ref: ResourceRef,
    grants: Mapping[Subject, Level],
    existing: GrantRecord | None,
    new_level: Level,
    expected: bool,
) -> None:
    granted = granted_for(principal, grants)
    allowed = can_set_grant(principal, ref, granted, existing=existing, new_level=new_level)
    assert allowed is expected


REMOVE_CASES = [
    pytest.param(who(), OWNER_KB, {}, row(user(PEER), MANAGE), True, id="owner-removes-mgr"),
    pytest.param(who(), OWNER_KB, {}, row(group(ROOT), MANAGE), True, id="owner-removes-dept"),
    pytest.param(
        who("knowledge.manage_any"), res(KB), {}, row(user(PEER), MANAGE), True, id="ma-removes"
    ),
    pytest.param(who(super_admin=True), res(KB), {}, row(EVERYONE, MANAGE), True, id="super"),
    pytest.param(who(), res(KB), MANAGER, row(user(ME), MANAGE), True, id="mgr-removes-self"),
    pytest.param(who(), res(KB), MANAGER, row(user(PEER), MANAGE), False, id="mgr-other-mgr"),
    pytest.param(who(), res(KB), MANAGER, row(user(PEER), EDIT), True, id="mgr-removes-editor"),
    pytest.param(who(), res(KB), MANAGER, row(EVERYONE, VIEW), True, id="mgr-removes-all-view"),
    pytest.param(who(), res(KB), MANAGER, row(group(ROOT), MANAGE), False, id="mgr-dept-mgr"),
    pytest.param(
        who(), res(KB), MANAGER_VIA_DEPT, row(group(ROOT), MANAGE), False, id="mgr-own-source"
    ),
    pytest.param(
        who(), res(KB), MANAGER_VIA_DEPT, row(user(ME), VIEW), True, id="dept-mgr-removes-self"
    ),
    pytest.param(who(), res(KB), {user(ME): EDIT}, row(user(ME), EDIT), False, id="editor-self"),
    pytest.param(who(), res(KB), {}, row(user(PEER), VIEW), False, id="stranger"),
    pytest.param(
        who("knowledge.read_any"), res(KB), {}, row(user(PEER), VIEW), False, id="read-any"
    ),
    pytest.param(
        who(), OWNER_KB, {}, row(user(PEER), VIEW, rid="res_2"), False, id="other-res-row"
    ),
    pytest.param(
        who("tool.manage"), res(TOOL, owner=None), {}, row(EVERYONE, USE, TOOL), True, id="tool"
    ),
]


@pytest.mark.parametrize(("principal", "ref", "grants", "existing", "expected"), REMOVE_CASES)
def test_can_remove_grant(
    principal: Principal,
    ref: ResourceRef,
    grants: Mapping[Subject, Level],
    existing: GrantRecord,
    expected: bool,
) -> None:
    granted = granted_for(principal, grants)
    assert can_remove_grant(principal, ref, granted, existing=existing) is expected
