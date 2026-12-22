"""智能体 HTTP 路由汇总：前缀 /api/admin/v1/agents（docs/design/agent-v1.md 第 8 节）。"""

from __future__ import annotations

from fastapi import APIRouter

from app.agent.api import agents, drafts, versions

AGENT_API_PREFIX = "/api/admin/v1/agents"

# 前缀在 include 时给：集合路由的路径是 ""，FastAPI 不允许前缀和路径同时为空
router = APIRouter(tags=["agents"])
for _module in (agents, drafts, versions):
    router.include_router(_module.router, prefix=AGENT_API_PREFIX)
