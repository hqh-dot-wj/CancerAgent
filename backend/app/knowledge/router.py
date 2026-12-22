"""知识库 HTTP 路由汇总：前缀 /api/admin/v1/knowledge-bases，各子路由按领域归属各 agent。"""

from __future__ import annotations

from fastapi import APIRouter

from app.knowledge.api import (
    bases,
    documents,
    documents_admin,
    missed,
    paragraphs,
    retrieval,
    sources,
    spaces,
    stats,
    terms,
)
from app.knowledge.api import eval as eval_api

KNOWLEDGE_API_PREFIX = "/api/admin/v1/knowledge-bases"

# 前缀在 include 时给：集合路由的路径是 ""，FastAPI 不允许前缀和路径同时为空
router = APIRouter(tags=["knowledge"])
_MODULES = (
    bases,
    stats,
    documents,
    documents_admin,
    sources,
    paragraphs,
    terms,
    retrieval,
    eval_api,
    missed,
    spaces,
)
for _module in _MODULES:
    router.include_router(_module.router, prefix=KNOWLEDGE_API_PREFIX)
