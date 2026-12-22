"""IAM 资源解析器：工具（docs/design/toolhub-v1.md 第 9.1 节）。

- 无所有者：owner_id 为空，count_owned 返回 0，转移是空操作（工具没有 transfer 动作，走不到这里）；
- 停用和吊销的照样返回：管理员还要能管它的授权；能不能调用由 check_bindings 另查（8.3）；
- 注册工具时授给全员「使用」（grant_everyone_use），和注册写在同一个会话、同一个事务里；
  删除时删掉它的全部授权行（delete_tool_grants），同样和删除同一个事务。两个函数都不提交。
- 授权的增删改沿用 IAM 的 /api/admin/v1/iam/resources/tool/{id}/grants；持有 tool.manage 的人
  对所有工具都有 grant。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils import utcnow
from app.iam.permissions import EVERYONE, Level, ResourceType
from app.iam.ports import GrantRecord, GrantStore
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRef, ResourceRegistry, ResourceResolver
from app.toolhub.tables import InstalledToolTable

__all__ = [
    "DEFAULT_GRANT_LEVEL",
    "ToolResolver",
    "delete_tool_grants",
    "grant_everyone_use",
    "register_toolhub_resources",
]

# 默认授权：全员「使用」；工具只有这一级可授（GRANTABLE_LEVELS）
DEFAULT_GRANT_LEVEL = Level.USE


class ToolResolver:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_resource(self, resource_id: str) -> ResourceRef | None:
        stmt = select(InstalledToolTable.name).where(InstalledToolTable.id == resource_id)
        name = (await self._session.execute(stmt)).scalar_one_or_none()
        if name is None:
            return None
        return ResourceRef(ResourceType.TOOL, resource_id, owner_id=None, name=name)

    async def transfer_owner(self, resource_id: str, new_owner_id: str) -> None:
        """无所有者，没有可改的列。"""
        _ = (resource_id, new_owner_id)

    async def count_owned(self, owner_id: str) -> int:
        _ = owner_id
        return 0

    async def transfer_all_owned(self, owner_id: str, new_owner_id: str) -> list[str]:
        _ = (owner_id, new_owner_id)
        return []


def _resolver(session: AsyncSession) -> ResourceResolver:
    return ToolResolver(session)


def register_toolhub_resources(registry: ResourceRegistry) -> None:
    """在 create_app 里登记（app/resolvers.py 的 register_all_resolvers）。"""
    registry.register(ResourceType.TOOL, _resolver)


async def grant_everyone_use(
    session: AsyncSession, tool_id: str, *, granted_by: str | None
) -> dict[str, Any]:
    """注册工具后授给全员「使用」，返回写进注册审计摘要的 default_grant（agent-v1.md 18.3）。

    经 IAM 的授权存储写，和注册同一个会话、同一个事务，一起提交或回滚。
    """
    store: GrantStore = SqlAlchemyIamStore(session)
    await store.upsert_resource_grant(
        GrantRecord(
            resource_type=ResourceType.TOOL,
            resource_id=tool_id,
            subject=EVERYONE,
            level=DEFAULT_GRANT_LEVEL,
            granted_by=granted_by,
            granted_at=utcnow(),
        )
    )
    return {
        "subject_type": EVERYONE.type.value,
        "subject_id": EVERYONE.id,
        "level": int(DEFAULT_GRANT_LEVEL),
    }


async def delete_tool_grants(session: AsyncSession, tool_id: str) -> int:
    """删除工具时删掉它的全部授权行，返回删了几行，可写进删除审计的摘要。

    和删除同一个事务。ID 不复用，留下的行不影响判定，但会出现在主体的授权列表里。
    """
    store: GrantStore = SqlAlchemyIamStore(session)
    return await store.delete_resource_grants(ResourceType.TOOL, tool_id)
