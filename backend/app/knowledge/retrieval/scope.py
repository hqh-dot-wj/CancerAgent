"""检索第 1 步：定范围（docs/design/knowledge-v1.md 第 8.2 节）。

只读 status='active' 的知识库，按服务空间分组（评测时按 space_override 分组），合并检索参数。
重排、改写模型：本次调用的参数优先，其次是所有库都相同的设置（knowledge-admin-v2.md 决策 2）。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import String, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.iam.permissions import ResourceType
from app.iam.principal import Principal
from app.iam.visibility import visible_condition
from app.knowledge.enums import KnowledgeBaseStatus
from app.knowledge.schemas.common import RetrievalDefaults, RetrievalOptions
from app.knowledge.tables import KnowledgeBaseTable

__all__ = [
    "KbScope",
    "RetrievalScope",
    "SpaceGroup",
    "load_scope",
    "resolve_rerank_target",
    "resolve_rewrite_target",
]

logger = logging.getLogger(__name__)

# 不传参数构造时 mypy 认不出位置参数写的默认值，统一用 model_validate 补齐
_CODE_DEFAULTS = RetrievalDefaults.model_validate({})


@dataclass(frozen=True, slots=True)
class KbScope:
    kb_id: uuid.UUID
    space_id: int  # 这次检索用的空间：服务空间，或评测指定的空间
    term_version: int
    chunk_count: int
    rerank_model_or_route: str | None
    query_model_or_route: str | None = None  # 库上配的查询改写模型


@dataclass(frozen=True, slots=True)
class SpaceGroup:
    """同一个空间里的库共用一条向量路；chunk_count 之和决定要不要精确扫描。"""

    space_id: int
    kb_ids: tuple[uuid.UUID, ...]
    chunk_count: int


@dataclass(frozen=True, slots=True)
class RetrievalScope:
    kbs: tuple[KbScope, ...]
    params: RetrievalDefaults

    @property
    def kb_ids(self) -> tuple[uuid.UUID, ...]:
        return tuple(kb.kb_id for kb in self.kbs)

    @property
    def term_versions(self) -> dict[uuid.UUID, int]:
        return {kb.kb_id: kb.term_version for kb in self.kbs}

    @property
    def groups(self) -> tuple[SpaceGroup, ...]:
        members: dict[int, list[KbScope]] = {}
        for kb in self.kbs:
            members.setdefault(kb.space_id, []).append(kb)
        return tuple(
            SpaceGroup(
                space_id=space_id,
                kb_ids=tuple(kb.kb_id for kb in kbs),
                chunk_count=sum(kb.chunk_count for kb in kbs),
            )
            for space_id, kbs in members.items()
        )


def _defaults_of(raw: Mapping[str, Any] | None, kb_id: uuid.UUID) -> RetrievalDefaults:
    """库里存的 JSON 缺字段时补默认值；坏数据不该让整次检索失败，退回代码默认值并记日志。"""
    try:
        return RetrievalDefaults.model_validate(raw or {})
    except ValidationError:
        logger.warning("知识库 %s 的 retrieval_defaults 不合法，改用默认值", kb_id)
        return _CODE_DEFAULTS


async def load_scope(
    session: AsyncSession,
    kb_ids: Sequence[uuid.UUID],
    options: RetrievalOptions | None,
    space_override: Mapping[uuid.UUID, int] | None = None,
    *,
    principal: Principal | None = None,
) -> RetrievalScope:
    """不存在、删除中或（给出 principal 时）无权访问的受控知识库直接不参与检索。"""
    wanted = list(dict.fromkeys(kb_ids))
    if not wanted:
        return RetrievalScope(kbs=(), params=_CODE_DEFAULTS.merged(options))
    kb = KnowledgeBaseTable
    conditions = [kb.id.in_(wanted), kb.status == KnowledgeBaseStatus.ACTIVE.value]
    if principal is not None:
        can_use = visible_condition(
            principal,
            ResourceType.KNOWLEDGE_BASE,
            id_column=cast(kb.id, String),
            owner_column=kb.owner_id,
            action="use",
        )
        conditions.append(or_(~kb.access_controlled, can_use))
    stmt = select(
        kb.id,
        kb.space_id,
        kb.term_version,
        kb.chunk_count,
        kb.retrieval_defaults,
        kb.rerank_model_or_route,
        kb.query_model_or_route,
    ).where(*conditions)
    result = await session.execute(stmt)
    rows = {row.id: row for row in result.all()}
    ordered = [rows[kb_id] for kb_id in wanted if kb_id in rows]
    overrides = space_override or {}
    scopes = tuple(
        KbScope(
            kb_id=row.id,
            space_id=overrides.get(row.id, row.space_id),
            term_version=row.term_version,
            chunk_count=row.chunk_count,
            rerank_model_or_route=row.rerank_model_or_route,
            query_model_or_route=row.query_model_or_route,
        )
        for row in ordered
    )
    first = _defaults_of(ordered[0].retrieval_defaults, ordered[0].id) if ordered else None
    params = (first or _CODE_DEFAULTS).merged(options)
    return RetrievalScope(kbs=scopes, params=params)


def _shared(values: Iterable[str | None]) -> str | None:
    """所有库都配了同一个非空值时返回它，否则返回 None。"""
    configured = set(values)
    if len(configured) != 1:
        return None
    (shared,) = configured
    return shared or None


def resolve_rerank_target(
    options: RetrievalOptions | None, kbs: Sequence[KbScope], default_route: str
) -> str | None:
    """本次调用的参数 > 所有库都相同的设置 > 配置默认值；都为空、或本次关掉重排时返回 None。"""
    if options is not None and not options.rerank:
        return None
    if options is not None and options.rerank_model_or_route:
        return options.rerank_model_or_route
    shared = _shared(kb.rerank_model_or_route for kb in kbs)
    return shared or default_route.strip() or None


def resolve_rewrite_target(options: RetrievalOptions | None, kbs: Sequence[KbScope]) -> str | None:
    """本次调用的参数 > 所有库都相同的改写模型；都没有时返回 None，开了改写也不执行（no_model）。

    只有 view 的人不能在请求里自选模型（接口层 403），但能用库上配的。
    """
    if options is not None and options.query_model_or_route:
        return options.query_model_or_route
    return _shared(kb.query_model_or_route for kb in kbs)
