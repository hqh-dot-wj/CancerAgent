"""外部引用源的端口与注册表（docs/design/model-hub-v2.md 第 6.8 节）。

模型中心不能依赖知识库，知识库的引用由知识库实现 ModelReferenceSource，在 create_app 里
登记到 app.state.model_references。知识库从 app.model_hub.service 导入这些名字。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.model_hub.domain.ports import ModelHubManageStore
from app.model_hub.domain.references import ExternalReference, ReferenceKind, ReferenceQuery
from app.model_hub.schemas.manage import ReferenceOut, ReferencesOut

__all__ = [
    "ExternalReference",
    "ModelReferenceRegistry",
    "ModelReferenceSource",
    "ReferenceKind",
    "ReferenceQuery",
    "collect_references",
    "references_out",
]


class ModelReferenceSource(Protocol):
    """一个上层模块对模型、路由、向量空间的引用；用调用方的会话查，和删除同一事务。"""

    async def find_references(
        self, session: AsyncSession, query: ReferenceQuery
    ) -> list[ExternalReference]: ...

    async def describe(
        self, session: AsyncSession, kind: str, ids: Sequence[str]
    ) -> dict[str, str]:
        """用量分组的名称：kind="kb" 时返回 {kb_id: 库名}；不认识的 kind 返回空字典。"""
        ...


class ModelReferenceRegistry:
    """进程内注册表：create_app 时登记，请求里只读。"""

    def __init__(self) -> None:
        self._sources: list[ModelReferenceSource] = []

    def register(self, source: ModelReferenceSource) -> None:
        self._sources.append(source)

    async def find_all(
        self, session: AsyncSession, query: ReferenceQuery
    ) -> list[ExternalReference]:
        """依次问每个登记的引用源；查询为空时不查库。"""
        if query.is_empty():
            return []
        found: list[ExternalReference] = []
        for source in self._sources:
            found.extend(await source.find_references(session, query))
        return found

    async def describe(
        self, session: AsyncSession, kind: str, ids: Sequence[str]
    ) -> dict[str, str]:
        """合并各引用源给出的名称；先登记的优先。"""
        if not ids:
            return {}
        names: dict[str, str] = {}
        for source in self._sources:
            for key, label in (await source.describe(session, kind, ids)).items():
                names.setdefault(key, label)
        return names


async def collect_references(
    store: ModelHubManageStore,
    query: ReferenceQuery,
    *,
    registry: ModelReferenceRegistry | None,
    session: AsyncSession | None,
) -> list[ExternalReference]:
    """模型中心内部的引用（路由、向量空间、升级关系）在前，知识库与配置的在后。

    和随后的删除用同一个会话；没有注册表或会话（不连数据库的装配）时只算内部引用。
    """
    internal = await store.find_internal_references(query)
    if registry is None or session is None:
        return internal
    return [*internal, *await registry.find_all(session, query)]


def references_out(refs: Sequence[ExternalReference]) -> ReferencesOut:
    return ReferencesOut(
        items=[
            ReferenceOut(kind=r.kind, id=r.id, label=r.label, field=r.field, target=r.target)
            for r in refs
        ]
    )
