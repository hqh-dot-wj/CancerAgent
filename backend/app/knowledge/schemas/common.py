"""知识库级策略：分块策略与检索参数（docs/design/knowledge-v1.md 第 5、8.4 节）。

知识库行里以 JSON 存这两个模型；读出时用 model_validate 补齐默认值，老数据缺字段也能用。
"""

from __future__ import annotations

from typing import Self

from pydantic import Field, model_validator

from app.core.schemas import BaseSchema
from app.knowledge.enums import ParseMode

__all__ = ["ChunkPolicy", "ParseMode", "RetrievalDefaults", "RetrievalOptions"]


class ChunkPolicy(BaseSchema):
    paragraph_max_chars: int = Field(1500, ge=200, le=8000)
    chunk_min_chars: int = Field(100, ge=20, le=2000)
    chunk_max_chars: int = Field(600, ge=100, le=4000)
    overlap_sentences: int = Field(1, ge=0, le=5)

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if not self.chunk_min_chars < self.chunk_max_chars <= self.paragraph_max_chars:
            raise ValueError("需要 chunk_min_chars < chunk_max_chars ≤ paragraph_max_chars")
        return self


class RetrievalDefaults(BaseSchema):
    """知识库级默认值。"""

    top_n: int = Field(5, ge=1, le=20)
    candidates_per_route: int = Field(50, ge=10, le=200)
    rerank_candidates: int = Field(40, ge=5, le=100)
    rrf_k: int = Field(60, ge=1, le=200)
    vector_weight: float = Field(1.0, ge=0, le=5)
    keyword_weight: float = Field(1.0, ge=0, le=5)
    rerank_threshold: float | None = Field(None, ge=0, le=1)
    max_vector_distance: float | None = Field(None, gt=0, le=2)
    token_budget: int = Field(3000, ge=200, le=32000)
    neighbor_window: int = Field(0, ge=0, le=3)
    # 默认是否改写查询；改写用库上的 query_model_or_route（knowledge-admin-v2.md 决策 2）
    rewrite_query: bool = False

    def merged(self, options: RetrievalOptions | None) -> RetrievalDefaults:
        """本次调用的覆盖值优先；覆盖值里为空的字段沿用本对象的值。"""
        if options is None:
            return self
        overrides = options.model_dump(
            include=set(RetrievalDefaults.model_fields), exclude_none=True
        )
        return self.model_copy(update=overrides)


class RetrievalOptions(BaseSchema):
    """单次调用的覆盖值，字段都可以为空。"""

    top_n: int | None = Field(None, ge=1, le=20)
    candidates_per_route: int | None = Field(None, ge=10, le=200)
    rerank_candidates: int | None = Field(None, ge=5, le=100)
    rrf_k: int | None = Field(None, ge=1, le=200)
    vector_weight: float | None = Field(None, ge=0, le=5)
    keyword_weight: float | None = Field(None, ge=0, le=5)
    rerank_threshold: float | None = Field(None, ge=0, le=1)
    max_vector_distance: float | None = Field(None, gt=0, le=2)
    token_budget: int | None = Field(None, ge=200, le=32000)
    neighbor_window: int | None = Field(None, ge=0, le=3)
    rerank_model_or_route: str | None = Field(None, min_length=1, max_length=128)
    rerank: bool = True
    tags: list[str] | None = Field(default=None, max_length=20)
    include_expired: bool | None = None
    rewrite_query: bool | None = None
    query_model_or_route: str | None = Field(None, min_length=1, max_length=128)
