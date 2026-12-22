"""知识库对模型、路由、向量空间的引用（docs/design/model-hub-v2.md 第 6.8 节）。

模型中心删除或停用模型、路由、向量空间前查这里；用量分组也从这里取库名。create_app 时登记到
app.state.model_references。查的是：

- 知识库的 space_id、pending_space_id、previous_space_id（空间），ocr/rerank/figure/query
  _model_or_route（模型 id 或路由别名；query 是查询改写模型，迁移 0009 起是独立列）；
- 进行中（未退役、未取消）的换模型的新旧空间；
- 配置 KNOWLEDGE_OCR/RERANK/FIGURE_DEFAULT_ROUTE。

用调用方的会话查（和删除同一事务），每类一条 IN 查询，不在循环里查库。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Collection, Iterable, Sequence
from typing import Any

from pydantic import ValidationError
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.knowledge.enums import MIGRATION_FINISHED_STATUSES
from app.knowledge.tables import KnowledgeBaseTable, SpaceMigrationTable
from app.model_hub.service import (
    ExternalReference,
    ModelReferenceRegistry,
    ReferenceKind,
    ReferenceQuery,
)

__all__ = ["KB_DESCRIBE_KIND", "KnowledgeModelReferences", "register_model_references"]

logger = logging.getLogger(__name__)

KB_DESCRIBE_KIND = "kb"
SPACE_FIELDS = ("space_id", "pending_space_id", "previous_space_id")
MODEL_FIELDS = (
    "ocr_model_or_route",
    "rerank_model_or_route",
    "figure_model_or_route",
    "query_model_or_route",
)
MIGRATION_FIELDS = ("from_space_id", "to_space_id")
# 配置项：环境变量名 → (Settings 字段, 给人看的名称)
CONFIG_ROUTES = {
    "KNOWLEDGE_OCR_DEFAULT_ROUTE": ("knowledge_ocr_default_route", "知识库默认 OCR 模型"),
    "KNOWLEDGE_RERANK_DEFAULT_ROUTE": ("knowledge_rerank_default_route", "知识库默认重排模型"),
    "KNOWLEDGE_FIGURE_DEFAULT_ROUTE": ("knowledge_figure_default_route", "知识库默认图片理解模型"),
}
_FINISHED = [status.value for status in MIGRATION_FINISHED_STATUSES]


def _matches(
    kind: ReferenceKind,
    row: Any,
    fields: Iterable[str],
    wanted: Collection[str],
) -> list[ExternalReference]:
    """一行里命中 wanted 的字段，一个字段一条引用；空间 id 按字符串比。"""
    found: list[ExternalReference] = []
    for name in fields:
        value = row._mapping[name]
        if value is not None and str(value) in wanted:
            found.append(ExternalReference(kind, str(row.id), row.name, name, str(value)))
    return found


def _settings_or_none() -> Settings | None:
    """进程配置：生产启动时已校验过；测试里缺必填项时不报引用，不让删除失败。"""
    try:
        return get_settings()
    except ValidationError:
        logger.warning("读不到进程配置，跳过知识库默认模型的引用检查")
        return None


class KnowledgeModelReferences:
    """ModelReferenceSource 的知识库实现。settings 不传时按需读进程配置。"""

    def __init__(self, settings_provider: Callable[[], Settings | None] | None = None) -> None:
        self._settings = settings_provider or _settings_or_none

    async def find_references(
        self, session: AsyncSession, query: ReferenceQuery
    ) -> list[ExternalReference]:
        targets = frozenset((*query.model_ids, *query.route_aliases))
        spaces = frozenset(query.space_ids)
        if not targets and not spaces:
            return []
        found = await self._base_refs(session, targets, spaces)
        if spaces:
            found.extend(await self._migration_refs(session, spaces))
        if targets:
            found.extend(self._config_refs(targets))
        return found

    async def describe(
        self, session: AsyncSession, kind: str, ids: Sequence[str]
    ) -> dict[str, str]:
        """kind="kb" 时返回 {kb_id: 库名}；不是合法 UUID 的 id、别的 kind 一律不认。"""
        if kind != KB_DESCRIBE_KIND:
            return {}
        wanted = _uuids(ids)
        if not wanted:
            return {}
        kb = KnowledgeBaseTable
        stmt = select(kb.id, kb.name).where(kb.id.in_(wanted))
        rows = (await session.execute(stmt)).all()
        return {str(row.id): row.name for row in rows}

    async def _base_refs(
        self, session: AsyncSession, targets: frozenset[str], spaces: frozenset[int]
    ) -> list[ExternalReference]:
        kb = KnowledgeBaseTable
        conditions: list[ColumnElement[bool]] = []
        if spaces:
            conditions += [getattr(kb, name).in_(spaces) for name in SPACE_FIELDS]
        if targets:
            conditions += [getattr(kb, name).in_(targets) for name in MODEL_FIELDS]
        columns = [getattr(kb, name) for name in (*SPACE_FIELDS, *MODEL_FIELDS)]
        stmt = select(kb.id, kb.name, *columns).where(or_(*conditions))
        rows = (await session.execute(stmt)).all()
        wanted_spaces = {str(space_id) for space_id in spaces}
        found: list[ExternalReference] = []
        for row in rows:
            found += _matches(ReferenceKind.KNOWLEDGE_BASE, row, SPACE_FIELDS, wanted_spaces)
            found += _matches(ReferenceKind.KNOWLEDGE_BASE, row, MODEL_FIELDS, targets)
        return found

    async def _migration_refs(
        self, session: AsyncSession, spaces: frozenset[int]
    ) -> list[ExternalReference]:
        """进行中的换模型：标签用知识库名，id 是迁移 id。"""
        m, kb = SpaceMigrationTable, KnowledgeBaseTable
        stmt = (
            select(m.id, kb.name, m.from_space_id, m.to_space_id)
            .join(kb, kb.id == m.kb_id)
            .where(
                m.status.not_in(_FINISHED),
                or_(m.from_space_id.in_(spaces), m.to_space_id.in_(spaces)),
            )
        )
        rows = (await session.execute(stmt)).all()
        wanted = {str(space_id) for space_id in spaces}
        found: list[ExternalReference] = []
        for row in rows:
            found += _matches(ReferenceKind.SPACE_MIGRATION, row, MIGRATION_FIELDS, wanted)
        return found

    def _config_refs(self, targets: frozenset[str]) -> list[ExternalReference]:
        settings = self._settings()
        if settings is None:
            return []
        found: list[ExternalReference] = []
        for env_name, (attr, label) in CONFIG_ROUTES.items():
            value = str(getattr(settings, attr) or "").strip()
            if value in targets:
                found.append(
                    ExternalReference(ReferenceKind.CONFIG, env_name, label, env_name, value)
                )
        return found


def _uuids(ids: Iterable[str]) -> list[uuid.UUID]:
    parsed: list[uuid.UUID] = []
    for raw in ids:
        try:
            parsed.append(uuid.UUID(str(raw)))
        except ValueError:
            continue
    return parsed


def register_model_references(registry: ModelReferenceRegistry) -> None:
    registry.register(KnowledgeModelReferences())
