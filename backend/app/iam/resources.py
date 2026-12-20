"""资源注册表：各资源模块（知识库、智能体……）登记「按 id 取资源、转移所有者」的实现。

- ResourceRegistry：应用级，启动时由资源模块注册，挂在 app.state.iam_resources。
- BoundResources：请求级，把解析器绑定到本请求的数据库会话（与 IAM 存储同一个事务）。

本期还没有资源模块注册。类型未注册时一律按「资源不存在」处理（默认拒绝）。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Annotated, Protocol

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.iam.deps import DbSessionDep
from app.iam.permissions import ResourceType


@dataclass(frozen=True, slots=True)
class ResourceRef:
    """授权判断用到的资源快照。无所有者资源（工具、模型）的 owner_id 为 None。"""

    resource_type: ResourceType
    resource_id: str
    owner_id: str | None
    name: str | None = None

    def __post_init__(self) -> None:
        # 资源模块可能直接传库里读出的字符串：统一成枚举，查动作表和比较类型才可靠
        object.__setattr__(self, "resource_type", ResourceType(self.resource_type))


class ResourceResolver(Protocol):
    """资源模块实现：只读写资源自己的表，授权行的增删由授权服务负责。"""

    async def get_resource(self, resource_id: str) -> ResourceRef | None:
        """不存在或已删除时返回 None。"""
        ...

    async def transfer_owner(self, resource_id: str, new_owner_id: str) -> None:
        """只改 owner_id。原所有者保留「管理」、删除新所有者原有授权行由授权服务在同一事务里做。"""
        ...

    async def count_owned(self, owner_id: str) -> int:
        """删除用户前检查他名下还有多少资源；无所有者资源返回 0。"""
        ...

    async def transfer_all_owned(self, owner_id: str, new_owner_id: str) -> list[str]:
        """删除用户时把他名下资源全部转给 new_owner_id，返回被转移的资源 id。

        授权服务据此在同一事务里删掉新所有者在这些资源上原有的授权行。
        """
        ...


ResolverFactory = Callable[[AsyncSession], ResourceResolver]


class BoundResources:
    """请求级：已绑定本请求数据库会话的各类资源解析器。"""

    __slots__ = ("_resolvers",)

    def __init__(self, resolvers: Mapping[ResourceType, ResourceResolver] | None = None) -> None:
        self._resolvers: dict[ResourceType, ResourceResolver] = dict(resolvers or {})

    def resolver(self, resource_type: ResourceType) -> ResourceResolver | None:
        """类型未注册时返回 None，调用方按「资源不存在」处理。"""
        return self._resolvers.get(resource_type)

    def types(self) -> tuple[ResourceType, ...]:
        return tuple(self._resolvers)

    def items(self) -> tuple[tuple[ResourceType, ResourceResolver], ...]:
        """全部已注册类型及其解析器，例如删除用户时逐类统计、转移名下资源。"""
        return tuple(self._resolvers.items())

    def __iter__(self) -> Iterator[ResourceType]:
        return iter(self.types())

    def __len__(self) -> int:
        return len(self._resolvers)

    def __contains__(self, resource_type: object) -> bool:
        return resource_type in self._resolvers


class ResourceRegistry:
    """应用级：资源类型 → 解析器工厂。"""

    def __init__(self) -> None:
        self._factories: dict[ResourceType, ResolverFactory] = {}

    def register(self, resource_type: ResourceType, factory: ResolverFactory) -> None:
        """同一类型只能注册一次：后注册的实现不能悄悄替换掉前一个的鉴权取数逻辑。"""
        rtype = ResourceType(resource_type)
        if rtype in self._factories:
            raise ValueError(f"资源类型已注册: {rtype.value}")
        self._factories[rtype] = factory

    def types(self) -> tuple[ResourceType, ...]:
        return tuple(self._factories)

    def bind(self, session: AsyncSession) -> BoundResources:
        return BoundResources({rtype: make(session) for rtype, make in self._factories.items()})


async def get_bound_resources(request: Request, session: DbSessionDep) -> BoundResources:
    """app.state 上没有注册表时视为空：所有资源都按「不存在」处理。"""
    registry = getattr(request.app.state, "iam_resources", None)
    if not isinstance(registry, ResourceRegistry):
        return BoundResources()
    return registry.bind(session)


BoundResourcesDep = Annotated[BoundResources, Depends(get_bound_resources)]
