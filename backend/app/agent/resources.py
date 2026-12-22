"""IAM 资源解析器：智能体（docs/design/agent-v1.md 第 11.1 节，iam-v1.md 第 6 节的资源模块接口）。

只读写 agent 自己的表；授权行的增删由 IAM 授权服务负责。
已删除的智能体按「不存在」处理：守卫返回 404，也不再能授权或转移。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import repo
from app.iam.permissions import ResourceType
from app.iam.resources import ResourceRef, ResourceRegistry, ResourceResolver

__all__ = ["AgentResolver", "register_agent_resources"]


class AgentResolver:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_resource(self, resource_id: str) -> ResourceRef | None:
        agent_id = repo.parse_uuid(resource_id)
        if agent_id is None:
            return None
        found = await repo.get_owner_and_name(self._session, agent_id)
        if found is None:
            return None
        owner_id, name = found
        return ResourceRef(ResourceType.AGENT, str(agent_id), owner_id=owner_id, name=name)

    async def transfer_owner(self, resource_id: str, new_owner_id: str) -> None:
        agent_id = repo.parse_uuid(resource_id)
        if agent_id is not None:
            await repo.set_owner(self._session, agent_id, new_owner_id)

    async def count_owned(self, owner_id: str) -> int:
        return await repo.count_owned_agents(self._session, owner_id)

    async def transfer_all_owned(self, owner_id: str, new_owner_id: str) -> list[str]:
        """已删除的也一起转：行还在，所有者不能指向已删除的用户。"""
        moved = await repo.set_owner_for_all(self._session, owner_id, new_owner_id)
        return [str(agent_id) for agent_id in moved]


def _resolver(session: AsyncSession) -> ResourceResolver:
    return AgentResolver(session)


def register_agent_resources(registry: ResourceRegistry) -> None:
    registry.register(ResourceType.AGENT, _resolver)
