"""授权主体与操作人的展示信息：用户显示姓名与用户名，部门显示名称与上级路径。

选人、角色成员、资源授权列表都用这里，保证同一个主体在各处显示一致。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable

from app.iam.permissions import EVERYONE_SUBJECT_ID, Subject, SubjectType
from app.iam.ports import GroupRecord, IamStore, UserRecord
from app.iam.schemas.common import SubjectOut, UserBrief

GROUP_PATH_SEPARATOR = " / "
EVERYONE_NAME = "全员"
MISSING_NAME = "已删除"


def group_paths(groups: Iterable[GroupRecord]) -> dict[str, str]:
    """每个部门的上级路径（不含自身），顶层部门为空串。"""
    by_id = {group.id: group for group in groups}
    paths: dict[str, str] = {}
    for group_id, group in by_id.items():
        names: list[str] = []
        parent_id = group.parent_id
        seen = {group_id}
        while parent_id is not None and parent_id in by_id and parent_id not in seen:
            seen.add(parent_id)
            parent = by_id[parent_id]
            names.append(parent.name)
            parent_id = parent.parent_id
        paths[group_id] = GROUP_PATH_SEPARATOR.join(reversed(names))
    return paths


def user_brief(user: UserRecord) -> UserBrief:
    return UserBrief(id=user.id, username=user.username, display_name=user.display_name)


def user_subject_out(user: UserRecord) -> SubjectOut:
    return SubjectOut(
        subject_type=SubjectType.USER,
        subject_id=user.id,
        name=user.display_name,
        detail=user.username,
    )


def group_subject_out(group: GroupRecord, paths: dict[str, str]) -> SubjectOut:
    return SubjectOut(
        subject_type=SubjectType.GROUP,
        subject_id=group.id,
        name=group.name,
        detail=paths.get(group.id) or None,
    )


def everyone_subject_out() -> SubjectOut:
    return SubjectOut(
        subject_type=SubjectType.EVERYONE, subject_id=EVERYONE_SUBJECT_ID, name=EVERYONE_NAME
    )


async def describe_subjects(
    store: IamStore, subjects: Collection[Subject]
) -> dict[Subject, SubjectOut]:
    """批量取主体展示信息；已删除的用户仍显示原姓名，找不到的主体显示「已删除」。"""
    user_ids = [s.id for s in subjects if s.type == SubjectType.USER]
    has_groups = any(s.type == SubjectType.GROUP for s in subjects)
    user_rows = await store.list_users_by_ids(user_ids, include_deleted=True)
    users = {u.id: u for u in user_rows}
    groups = await store.list_groups() if has_groups else []
    groups_by_id = {g.id: g for g in groups}
    paths = group_paths(groups)
    described: dict[Subject, SubjectOut] = {}
    for subject in subjects:
        described[subject] = _describe_one(subject, users, groups_by_id, paths)
    return described


def _describe_one(
    subject: Subject,
    users: dict[str, UserRecord],
    groups: dict[str, GroupRecord],
    paths: dict[str, str],
) -> SubjectOut:
    if subject.type == SubjectType.EVERYONE:
        return everyone_subject_out()
    if subject.type == SubjectType.USER and subject.id in users:
        return user_subject_out(users[subject.id])
    if subject.type == SubjectType.GROUP and subject.id in groups:
        return group_subject_out(groups[subject.id], paths)
    return SubjectOut(subject_type=subject.type, subject_id=subject.id, name=MISSING_NAME)


async def describe_users(store: IamStore, user_ids: Collection[str]) -> dict[str, UserBrief]:
    """批量取操作人（如 granted_by）的简要信息，含已删除用户。"""
    ids = [uid for uid in set(user_ids) if uid]
    if not ids:
        return {}
    users = await store.list_users_by_ids(ids, include_deleted=True)
    return {user.id: user_brief(user) for user in users}
