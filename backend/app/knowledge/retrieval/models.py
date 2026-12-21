"""检索的请求与结果（docs/design/knowledge-v1.md 第 8.1 节）。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.iam.principal import Principal
from app.knowledge.retrieval.trace import RetrievalTrace
from app.knowledge.schemas.common import RetrievalOptions
from app.model_hub.domain import AttributionContext, DataResidency

__all__ = [
    "RetrievalOutcome",
    "RetrievalRequest",
    "RetrievalResult",
    "RetrievedParagraph",
    "knowledge_attribution",
]


def knowledge_attribution(user_id: str | None = None) -> AttributionContext:
    """知识库自己发起的 embed、rerank 不另设驻留上限（第 0 节）：发往哪里由所选模型决定。

    和入库向量化、换模型回填的取值一致；否则选了境外向量模型的库，入库能成功、检索却被拒。
    运行时代表对话检索时，应传入对话自己的归因，由它的合规边界把关。
    """
    return AttributionContext(user_id=user_id, max_data_residency=DataResidency.OVERSEAS)


@dataclass(frozen=True, slots=True)
class RetrievalRequest:
    """传入 principal 时，对 access_controlled=true 的知识库按 IAM use 权限求交过滤。"""

    kb_ids: tuple[uuid.UUID, ...]
    query: str
    options: RetrievalOptions | None = None
    attribution: AttributionContext = field(default_factory=knowledge_attribution)
    principal: Principal | None = None
    history: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class RetrievedParagraph:
    """返回单位是段落：content 是段落正文，chunk_ids 是这个段落里命中的分块（得分最高的在前）。

    content_sha 是段落的 paragraph_sha（第 8.5 节）：评测按它判定命中。
    """

    paragraph_id: uuid.UUID
    kb_id: uuid.UUID
    document_id: uuid.UUID
    document_name: str
    title_path: tuple[str, ...]
    content: str
    page_start: int | None
    page_end: int | None
    chunk_ids: tuple[uuid.UUID, ...]
    rrf_score: float
    rerank_score: float | None
    vector_distance: float | None
    token_count: int
    content_sha: str
    context_before: tuple[str, ...] = ()
    context_after: tuple[str, ...] = ()
    matched_questions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    paragraphs: tuple[RetrievedParagraph, ...]
    trace: RetrievalTrace


@dataclass(frozen=True, slots=True)
class RetrievalOutcome:
    """检索结果加上各路自己的段落名次：评测的 vector_recall_at_5 只看向量路的前 5 名。

    route_paragraph_shas 的键是路名（v:<空间 id>、kw），值是这一路按名次去重后的段落的 content_sha。
    """

    result: RetrievalResult
    route_paragraph_shas: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
