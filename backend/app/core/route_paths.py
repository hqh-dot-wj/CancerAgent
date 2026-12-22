"""请求匹配到的路由的完整路径模板。

FastAPI 0.168 起 include_router 不再把子路由复制进 app.routes，scope["route"].path 只有子路由
自己那一段（如 /usage/summary）。拒绝审计、限流键、请求指标都要完整模板
（/api/admin/v1/model-hub/usage/summary），否则不同模块里相同的相对路径会混在一起。
"""

from __future__ import annotations

from fastapi.routing import iter_route_contexts
from starlette.types import Scope

__all__ = ["route_template"]

_STATE_KEY = "route_templates"


def _templates(app: object) -> dict[int, str]:
    """按路由对象建「对象 id → 完整模板」表，第一次用到时建好放在 app.state 上，之后复用。"""
    state = getattr(app, "state", None)
    cached = getattr(state, _STATE_KEY, None)
    if isinstance(cached, dict):
        return cached
    routes = getattr(app, "routes", None) or []
    table = {
        id(ctx.original_route): ctx.path_format
        for ctx in iter_route_contexts(routes)
        if ctx.path_format is not None
    }
    if state is not None:
        setattr(state, _STATE_KEY, table)
    return table


def route_template(scope: Scope) -> str | None:
    """匹配到的路由的完整模板；没有匹配到路由时返回 None，表里查不到时退回路由自己的 path。"""
    route = scope.get("route")
    if route is None:
        return None
    fallback = getattr(route, "path", None)
    app = scope.get("app")
    if app is None:
        return fallback
    return _templates(app).get(id(route), fallback)
