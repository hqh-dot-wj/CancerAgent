"""运行时 HTTP 路由汇总：前缀 /api/admin/v1（docs/design/agent-v1.md 第 8 节运行一组）。"""

from __future__ import annotations

from fastapi import APIRouter

from app.runtime.api import debug_runs, pending, runs

RUNTIME_API_PREFIX = "/api/admin/v1"

router = APIRouter(tags=["runs"])
for _module in (debug_runs, runs, pending):
    router.include_router(_module.router, prefix=RUNTIME_API_PREFIX)
