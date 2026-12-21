"""IAM 资源解析器：知识库（docs/design/iam-v1.md 第 6 节的资源模块接口）。

只读写 knowledge_base 自己的表；授权行的增删由 IAM 授权服务负责。
删除中的知识库按「不存在」处理：守卫返回 404，也不再能授权或转移。
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.iam.permissions import ResourceType
from app.iam.resources import ResourceRef, ResourceRegistry, ResourceResolver
from app.knowledge.enums import KnowledgeBaseStatus
from app.knowledge.tables import KnowledgeBaseTable

__all__ = ["KnowledgeBaseResolver", "parse_kb_id", "register_knowledge_resources"]

_ACTIVE = KnowledgeBaseStatus.ACTIVE.value


def parse_kb_id(raw: str) -> uuid.UUID | None:
    """路径里的 id 不是合法 UUID 时按不存在处理（调用方返回 404）。"""
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


class KnowledgeBaseResolver:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_resource(self, resource_id: str) -> ResourceRef | None:
        kb_id = parse_kb_id(resource_id)
        if kb_id is None:
            return None
        stmt = select(KnowledgeBaseTable.owner_id, KnowledgeBaseTable.name).where(
            KnowledgeBaseTable.id == kb_id, KnowledgeBaseTable.status == _ACTIVE
        )
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return None
        return ResourceRef(
            ResourceType.KNOWLEDGE_BASE, str(kb_id), owner_id=row.owner_id, name=row.name
        )

    async def transfer_owner(self, resource_id: str, new_owner_id: str) -> None:
        kb_id = parse_kb_id(resource_id)
        if kb_id is None:
            return
        stmt = (
            update(KnowledgeBaseTable)
            .where(KnowledgeBaseTable.id == kb_id)
            .values(
                owner_id=new_owner_id,
                version=KnowledgeBaseTable.version + 1,
                updated_at=func.now(),
            )
        )
        await self._session.execute(stmt)

    async def count_owned(self, owner_id: str) -> int:
        stmt = (
            select(func.count())
            .select_from(KnowledgeBaseTable)
            .where(KnowledgeBaseTable.owner_id == owner_id, KnowledgeBaseTable.status == _ACTIVE)
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def transfer_all_owned(self, owner_id: str, new_owner_id: str) -> list[str]:
        """删除中的库也一起转：它们的行还在，删完之前所有者不能指向已删除的用户。"""
        stmt = (
            update(KnowledgeBaseTable)
            .where(KnowledgeBaseTable.owner_id == owner_id)
            .values(
                owner_id=new_owner_id,
                version=KnowledgeBaseTable.version + 1,
                updated_at=func.now(),
            )
            .returning(KnowledgeBaseTable.id)
        )
        moved = (await self._session.execute(stmt)).scalars().all()
        return [str(kb_id) for kb_id in moved]


def _resolver(session: AsyncSession) -> ResourceResolver:
    return KnowledgeBaseResolver(session)


def register_knowledge_resources(registry: ResourceRegistry) -> None:
    registry.register(ResourceType.KNOWLEDGE_BASE, _resolver)
