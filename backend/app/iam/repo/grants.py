"""资源授权存储：同一资源上每个主体一行，级别 1 查看 / 2 使用 / 3 编辑 / 4 管理。"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import ColumnElement, RowMapping, and_, delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.iam.permissions import EVERYONE_SUBJECT_ID, Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord
from app.iam.repo._common import (
    RepoBase,
    as_utc,
    guarded_write,
    subject_key,
    subject_keys,
    unique,
)
from app.iam.tables import ResourceGrantTable

GRANT_COLUMNS = (
    ResourceGrantTable.resource_type,
    ResourceGrantTable.resource_id,
    ResourceGrantTable.subject_type,
    ResourceGrantTable.subject_id,
    ResourceGrantTable.level,
    ResourceGrantTable.granted_by,
    ResourceGrantTable.granted_at,
)
GRANT_ORDER = (
    ResourceGrantTable.granted_at,
    ResourceGrantTable.subject_type,
    ResourceGrantTable.subject_id,
)
GRANT_KEY = (
    ResourceGrantTable.resource_type,
    ResourceGrantTable.resource_id,
    ResourceGrantTable.subject_type,
    ResourceGrantTable.subject_id,
)
# 所有者不落授权表，只能转移，可写入的级别是 查看 ~ 管理
STORABLE_LEVELS = frozenset({Level.VIEW, Level.USE, Level.EDIT, Level.MANAGE})


def grant_record(row: RowMapping) -> GrantRecord:
    return GrantRecord(
        resource_type=ResourceType(row["resource_type"]),
        resource_id=row["resource_id"],
        subject=Subject(SubjectType(row["subject_type"]), row["subject_id"]),
        level=Level(row["level"]),
        granted_by=row["granted_by"],
        granted_at=as_utc(row["granted_at"]),
    )


def validate_grant(grant: GrantRecord) -> None:
    """与表上的 CHECK 约束一致，提前拒绝非法级别和非法的「全员」主体。"""
    if Level(grant.level) not in STORABLE_LEVELS:
        raise ValueError(f"授权级别只能是查看到管理，收到 {int(grant.level)}")
    subject_type = SubjectType(grant.subject.type)
    if subject_type == SubjectType.EVERYONE and grant.subject.id != EVERYONE_SUBJECT_ID:
        raise ValueError("全员主体的 id 必须是 '*'")


def on_resource(resource_type: ResourceType, resource_id: str) -> ColumnElement[bool]:
    return and_(
        ResourceGrantTable.resource_type == ResourceType(resource_type).value,
        ResourceGrantTable.resource_id == resource_id,
    )


def of_subject(subject: Subject) -> ColumnElement[bool]:
    subject_type, subject_id = subject_key(subject)
    return and_(
        ResourceGrantTable.subject_type == subject_type,
        ResourceGrantTable.subject_id == subject_id,
    )


class GrantRepo(RepoBase):
    async def list_resource_grants(
        self, resource_type: ResourceType, resource_id: str
    ) -> list[GrantRecord]:
        stmt = (
            select(*GRANT_COLUMNS)
            .where(on_resource(resource_type, resource_id))
            .order_by(*GRANT_ORDER)
        )
        rows = (await self._session.execute(stmt)).mappings().all()
        return [grant_record(row) for row in rows]

    async def get_resource_grant(
        self, resource_type: ResourceType, resource_id: str, subject: Subject
    ) -> GrantRecord | None:
        stmt = select(*GRANT_COLUMNS).where(
            on_resource(resource_type, resource_id), of_subject(subject)
        )
        row = (await self._session.execute(stmt)).mappings().first()
        return grant_record(row) if row is not None else None

    async def upsert_resource_grant(self, grant: GrantRecord) -> GrantRecord:
        """同一主体已有授权时改级别，并以本次的授权人、授权时间为准。"""
        validate_grant(grant)
        subject_type, subject_id = subject_key(grant.subject)
        inserted = pg_insert(ResourceGrantTable).values(
            resource_type=ResourceType(grant.resource_type).value,
            resource_id=grant.resource_id,
            subject_type=subject_type,
            subject_id=subject_id,
            level=int(grant.level),
            granted_by=grant.granted_by,
            granted_at=as_utc(grant.granted_at),
        )
        stmt = inserted.on_conflict_do_update(
            index_elements=GRANT_KEY,
            set_={
                "level": inserted.excluded.level,
                "granted_by": inserted.excluded.granted_by,
                "granted_at": inserted.excluded.granted_at,
            },
        ).returning(*GRANT_COLUMNS)
        async with guarded_write(self._session):
            row = (await self._session.execute(stmt)).mappings().one()
        return grant_record(row)

    async def delete_resource_grant(
        self, resource_type: ResourceType, resource_id: str, subject: Subject
    ) -> bool:
        stmt = (
            delete(ResourceGrantTable)
            .where(on_resource(resource_type, resource_id), of_subject(subject))
            .returning(ResourceGrantTable.subject_id)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).first() is not None

    async def delete_resource_grants(self, resource_type: ResourceType, resource_id: str) -> int:
        stmt = (
            delete(ResourceGrantTable)
            .where(on_resource(resource_type, resource_id))
            .returning(ResourceGrantTable.subject_id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.execute(stmt)).all())

    async def delete_subject_grants(self, subject: Subject) -> int:
        stmt = (
            delete(ResourceGrantTable)
            .where(of_subject(subject))
            .returning(ResourceGrantTable.resource_id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.execute(stmt)).all())

    async def delete_subject_resource_grants(
        self, subject: Subject, resources: Collection[tuple[ResourceType, str]]
    ) -> int:
        """一条 DELETE 删掉该主体在这批资源（可跨类型）上的授权行；resources 为空时不发 SQL。"""
        keys = unique((ResourceType(kind).value, resource_id) for kind, resource_id in resources)
        if not keys:
            return 0
        resource = tuple_(ResourceGrantTable.resource_type, ResourceGrantTable.resource_id)
        stmt = (
            delete(ResourceGrantTable)
            .where(of_subject(subject), resource.in_(keys))
            .returning(ResourceGrantTable.resource_id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.execute(stmt)).all())

    async def list_max_grant_levels(
        self,
        resource_type: ResourceType,
        resource_ids: Collection[str],
        subjects: Collection[Subject],
    ) -> dict[str, Level]:
        """一条 GROUP BY：每个资源上任一主体的最高级别；没有授权的资源不出现在结果里。"""
        ids = unique(resource_ids)
        keys = subject_keys(subjects)
        if not ids or not keys:
            return {}
        grant = ResourceGrantTable
        stmt = (
            select(grant.resource_id, func.max(grant.level))
            .where(
                grant.resource_type == ResourceType(resource_type).value,
                grant.resource_id.in_(ids),
                tuple_(grant.subject_type, grant.subject_id).in_(keys),
            )
            .group_by(grant.resource_id)
        )
        rows = (await self._session.execute(stmt)).all()
        return {resource_id: Level(level) for resource_id, level in rows}
