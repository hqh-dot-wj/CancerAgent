"""模型、路由、向量空间被谁引用（docs/design/model-hub-v2.md 第 6.8 节）。

删除前查引用、停用前提示影响面都用它。模型中心自己能算的（路由、空间、升级关系）由
manage_repo 算；知识库的引用由知识库登记的 ModelReferenceSource 提供（admin/references.py）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = ["ExternalReference", "ReferenceKind", "ReferenceQuery"]


class ReferenceKind(StrEnum):
    """引用方的类别：前三项是模型中心内部，其余来自知识库、配置和智能体。"""

    ROUTE = "route"
    EMBEDDING_SPACE = "embedding_space"
    MODEL = "model"
    KNOWLEDGE_BASE = "knowledge_base"
    SPACE_MIGRATION = "space_migration"
    CONFIG = "config"
    AGENT = "agent"


@dataclass(frozen=True, slots=True)
class ReferenceQuery:
    """要查的被引用对象：模型 id、路由别名、向量空间 id，可以同时查几类。"""

    model_ids: tuple[str, ...] = ()
    route_aliases: tuple[str, ...] = ()
    space_ids: tuple[int, ...] = ()

    def is_empty(self) -> bool:
        return not (self.model_ids or self.route_aliases or self.space_ids)


@dataclass(frozen=True, slots=True)
class ExternalReference:
    """一处引用。

    field 是引用方的字段（如 ocr_model_or_route、space_id、KNOWLEDGE_OCR_DEFAULT_ROUTE），
    target 是被引用的模型 id、路由别名或空间 id 的字符串形式。
    """

    kind: ReferenceKind
    id: str
    label: str
    field: str
    target: str
