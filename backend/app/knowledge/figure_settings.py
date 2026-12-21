"""知识库图片理解设置的校验（docs/design/knowledge-figures-v1.md 第 7 节）。

新建时整体校验；更新时只有图片模式、图片模型或外发开关变了才校验，
这样模型后来被停用的库仍能改名字、改描述。库里另有 CHECK 兜住「开了图片理解但不许外发」。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.core.config import Settings
from app.core.errors import AppError
from app.knowledge.enums import FigureMode
from app.knowledge.errors import (
    figure_model_not_vision,
    figure_model_required,
    figure_requires_external_parse,
)
from app.knowledge.ports import ModelHubPort
from app.knowledge.schemas.bases import KnowledgeBaseCreateIn
from app.knowledge.tables import KnowledgeBaseTable

__all__ = [
    "FIGURE_CHECKED_FIELDS",
    "figure_create_error",
    "figure_settings_error",
    "figure_update_error",
]

# 这些字段变了才重新校验图片设置
FIGURE_CHECKED_FIELDS = frozenset({"figure_mode", "figure_model_or_route", "allow_external_parse"})


async def figure_settings_error(
    *,
    mode: str,
    allow_external_parse: bool,
    model_or_route: str | None,
    default_route: str,
    model_hub: ModelHubPort,
) -> AppError | None:
    """不合规时返回要抛的错误；图片理解关着时什么都不查。"""
    if mode == FigureMode.OFF.value:
        return None
    if not allow_external_parse:
        return figure_requires_external_parse()
    target = model_or_route or default_route
    if not target:
        return figure_model_required()
    if not await model_hub.supports_vision(target):
        return figure_model_not_vision(target)
    return None


async def figure_create_error(
    data: KnowledgeBaseCreateIn,
    allow_external_parse: bool,
    settings: Settings,
    model_hub: ModelHubPort,
) -> AppError | None:
    """allow_external_parse 是按配置补齐默认值之后的值。"""
    return await figure_settings_error(
        mode=data.figure_mode.value,
        allow_external_parse=allow_external_parse,
        model_or_route=data.figure_model_or_route,
        default_route=settings.knowledge_figure_default_route,
        model_hub=model_hub,
    )


async def figure_update_error(
    row: KnowledgeBaseTable,
    changed: Mapping[str, Any],
    settings: Settings,
    model_hub: ModelHubPort,
) -> AppError | None:
    """按改完之后的值校验；没动到 FIGURE_CHECKED_FIELDS 时不查。"""
    if not changed.keys() & FIGURE_CHECKED_FIELDS:
        return None
    return await figure_settings_error(
        mode=changed.get("figure_mode", row.figure_mode),
        allow_external_parse=changed.get("allow_external_parse", row.allow_external_parse),
        model_or_route=changed.get("figure_model_or_route", row.figure_model_or_route),
        default_route=settings.knowledge_figure_default_route,
        model_hub=model_hub,
    )
