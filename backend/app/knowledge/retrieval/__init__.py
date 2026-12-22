"""混合检索：pgvector 向量路 + jieba/tsvector 关键词路、RRF 融合、网关重排、评测。

运行时（runtime）只经由本包调用知识库，公开的名字都从这里取。
"""

from app.knowledge.retrieval.evaluation import (
    CaseResult,
    EvalCaseRecord,
    EvalReport,
    evaluate,
    load_eval_cases,
)
from app.knowledge.retrieval.missed import report_missed_query
from app.knowledge.retrieval.models import (
    RetrievalOutcome,
    RetrievalRequest,
    RetrievalResult,
    RetrievedParagraph,
    knowledge_attribution,
)
from app.knowledge.retrieval.service import RetrievalService
from app.knowledge.retrieval.trace import (
    BudgetTrace,
    CandidateTrace,
    RerankTrace,
    RetrievalTrace,
    RewriteTrace,
    RouteTrace,
)

__all__ = [
    "BudgetTrace",
    "CandidateTrace",
    "CaseResult",
    "EvalCaseRecord",
    "EvalReport",
    "RerankTrace",
    "RetrievalOutcome",
    "RetrievalRequest",
    "RetrievalResult",
    "RetrievalService",
    "RetrievalTrace",
    "RetrievedParagraph",
    "RewriteTrace",
    "RouteTrace",
    "evaluate",
    "knowledge_attribution",
    "load_eval_cases",
    "report_missed_query",
]
