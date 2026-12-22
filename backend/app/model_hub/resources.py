"""IAM 资源解析器：模型和路由（docs/design/agent-v1.md 第 18.2、18.3 节）。

- ResourceType.MODEL 一个类型同时管模型和路由，按 ID 前缀区分：mdl_ 查 model，mrt_ 查 model_route；
  前缀不认识的按不存在处理。
- 无所有者：owner_id 为空，count_owned 返回 0，转移是空操作（模型没有 transfer 动作，走不到这里）。
- 停用的照样返回：管理员还要能管它的授权；停没停用由发布校验另查（targets.describe_targets）。
- 新建模型、路由时授给全员「使用」（grant_everyone_use），和新建写在同一个会话、同一个事务里；
  删除时删掉它的全部授权行（delete_model_grants），同样和删除同一个事务。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils import utcnow
from app.iam.permissions import EVERYONE, Level, ResourceType
from app.iam.ports import GrantRecord, GrantStore
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRef, ResourceRegistry, ResourceResolver
from app.model_hub.tables import ModelRouteTable, ModelTable

__all__ = [
    "MODEL_ID_PREFIX",
    "ROUTE_ID_PREFIX",
    "ModelResolver",
    "delete_model_grants",
    "grant_everyone_use",
    "register_model_resources",
]

MODEL_ID_PREFIX = "mdl_"
ROUTE_ID_PREFIX = "mrt_"
# 默认授权：全员「使用」。迁移 0010 给存量补的是同一行
DEFAULT_GRANT_LEVEL = Level.USE


def _name_query(resource_id: str) -> Select[str] | None:
    """模型的名称取显示名，路由取别名；前缀不认识时返回 None。"""
    if resource_id.startswith(MODEL_ID_PREFIX):
        return select(ModelTable.display_name).where(ModelTable.id == resource_id)
    if resource_id.startswith(ROUTE_ID_PREFIX):
        return select(ModelRouteTable.alias).where(ModelRouteTable.id == resource_id)
    return None


class ModelResolver:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_resource(self, resource_id: str) -> ResourceRef | None:
        stmt = _name_query(resource_id)
        if stmt is None:
            return None
        name = (await self._session.execute(stmt)).scalar_one_or_none()
        if name is None:
            return None
        return ResourceRef(ResourceType.MODEL, resource_id, owner_id=None, name=name)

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
    return ModelResolver(session)


def register_model_resources(registry: ResourceRegistry) -> None:
    registry.register(ResourceType.MODEL, _resolver)


async def grant_everyone_use(
    session: AsyncSession | None, resource_id: str, *, granted_by: str | None
) -> dict[str, Any] | None:
    """新建模型或路由后授给全员「使用」，返回写进新建审计摘要的 default_grant。

    经 IAM 的授权存储写，和新建同一个会话、同一个事务，一起提交或回滚。
    没有数据库会话（内存存储的装配，审计同样不写）时什么都不做，返回 None。
    """
    if not isinstance(session, AsyncSession):
        return None
    store: GrantStore = SqlAlchemyIamStore(session)
    await store.upsert_resource_grant(
        GrantRecord(
            resource_type=ResourceType.MODEL,
            resource_id=resource_id,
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


async def delete_model_grants(session: AsyncSession | None, resource_id: str) -> int | None:
    """删除模型或路由时删掉它的全部授权行，返回删了几行，写进删除审计的摘要。

    和 IAM 删除知识库、智能体的授权一样经授权存储，和删除同一个事务。ID 不复用，留下的行
    不影响判定，但会出现在主体的授权列表里。没有数据库会话时什么都不做，返回 None。
    """
    if not isinstance(session, AsyncSession):
        return None
    store: GrantStore = SqlAlchemyIamStore(session)
    return await store.delete_resource_grants(ResourceType.MODEL, resource_id)
