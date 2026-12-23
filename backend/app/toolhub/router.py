"""工具中心 HTTP 路由汇总：前缀 /api/admin/v1（toolhub-v1.md 第 9.2 节、store-v1.md 7.7）。

各文件里写全路径（/tools、/agents/{agent_id}/tool-bindings、/egress-rules……），同 runtime 的写法。
由 app/main.py 挂载。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.toolhub.api import (
    bindings,
    egress_rules,
    functions,
    http_credentials,
    operations,
    packages,
    store,
    tools,
)

TOOLHUB_API_PREFIX = "/api/admin/v1"

router = APIRouter(tags=["toolhub"])
# tools 在 operations 之前：/tools/test-connection 要先于 /tools/{tool_id}/… 匹配
_MODULES = (
    tools,
    functions,
    packages,
    operations,
    bindings,
    http_credentials,
    egress_rules,
    store,
)
for _module in _MODULES:
    router.include_router(_module.router, prefix=TOOLHUB_API_PREFIX)
