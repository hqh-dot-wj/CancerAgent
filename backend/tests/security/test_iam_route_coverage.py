"""路由覆盖：每个 /api/ 接口要么挂了 IAM 守卫，要么登记为公开接口（deps.PUBLIC_API_ROUTES）。

新加的接口忘了配权限时，这里会直接失败，而不是等上线后被越权访问。
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts

from app.core.csrf import CSRF_EXEMPT_PREFIXES
from app.iam.deps import PUBLIC_API_ROUTES, current_principal, guard_label, resolve_principal
from app.main import create_app
from app.model_hub.api.deps import LIST_GUARD_LABEL

pytestmark = pytest.mark.security


# 读会话 Cookie 的依赖：挂了它们的接口就是靠 Cookie 认证的
SESSION_DEPENDENCIES = frozenset({resolve_principal, current_principal})


def _calls(dependant: Dependant) -> set[object]:
    """依赖树里全部被调用的函数。"""
    calls: set[object] = set()
    pending = [dependant]
    while pending:
        current = pending.pop()
        if current.call is not None:
            calls.add(current.call)
        pending.extend(current.dependencies)
    return calls


def _guard_labels(dependant: Dependant) -> set[str]:
    """依赖树里全部 IAM 守卫的标签。"""
    labels: set[str] = set()
    pending = [dependant]
    while pending:
        current = pending.pop()
        label = guard_label(current.call) if current.call is not None else None
        if label is not None:
            labels.add(label)
        pending.extend(current.dependencies)
    return labels


@dataclass(frozen=True)
class _Route:
    """一个实际生效的接口：路径含 include 时的前缀，依赖树含 include 时追加的依赖。"""

    path: str
    methods: frozenset[str]
    dependant: Dependant


def _api_routes() -> list[_Route]:
    """应用里全部 /api/ 接口。

    FastAPI 0.168 起 include_router 不再把子路由复制进 app.routes，而是挂一个包装对象，
    只遍历 app.routes 里的 APIRoute 会漏掉所有 include 进来的接口，所以用 iter_route_contexts 展开。
    """
    app = create_app(validate_settings_on_startup=False)
    routes = [
        _Route(path=ctx.path, methods=frozenset(ctx.methods), dependant=ctx.dependant)
        for ctx in iter_route_contexts(app.routes)
        if isinstance(ctx.original_route, APIRoute) and (ctx.path or "").startswith("/api/")
    ]
    assert routes, "没有找到任何 /api/ 接口，遍历方式可能已失效"
    return routes


def test_every_api_route_is_guarded_or_public() -> None:
    unguarded = [
        f"{method} {route.path}"
        for route in _api_routes()
        for method in sorted(route.methods)
        if (method, route.path) not in PUBLIC_API_ROUTES and not _guard_labels(route.dependant)
    ]
    assert unguarded == [], f"这些接口既没有守卫也没登记为公开接口: {unguarded}"


def test_model_hub_routes_require_model_permissions() -> None:
    """模型中心后台接口按读写挂「查看模型」「管理模型」。

    模型、路由列表带 action=use 时只要登录（agent-v1.md 18.4），守卫标签是 LIST_GUARD_LABEL。
    """
    model_routes = [r for r in _api_routes() if r.path.startswith("/api/admin/v1/model-hub/")]
    assert model_routes, "没有找到模型中心接口"
    allowed = {"permission:model.read", "permission:model.manage", LIST_GUARD_LABEL}
    for route in model_routes:
        labels = _guard_labels(route.dependant)
        assert labels & allowed, route.path
        if "GET" not in route.methods:
            assert "permission:model.manage" in labels, route.path


def test_public_routes_exist_and_carry_no_guard() -> None:
    """公开名单里的每一项都对应真实接口，且这些接口确实没挂守卫（名单不留死条目）。"""
    routes = {(method, route.path): route for route in _api_routes() for method in route.methods}
    missing = sorted(f"{method} {path}" for method, path in PUBLIC_API_ROUTES - routes.keys())
    assert missing == [], f"公开名单里的接口不存在: {missing}"
    guarded = sorted(
        f"{method} {path}"
        for method, path in PUBLIC_API_ROUTES
        if _guard_labels(routes[(method, path)].dependant)
    )
    assert guarded == [], f"这些接口已挂守卫，应从公开名单移除: {guarded}"


def test_csrf_exempt_routes_do_not_use_cookie_sessions() -> None:
    """CSRF 豁免前缀下的接口不能靠 Cookie 会话认证，否则跨站请求可以借用户的 Cookie 写数据。"""
    cookie_routes = [
        route.path
        for route in _api_routes()
        if route.path.startswith(CSRF_EXEMPT_PREFIXES)
        and (_calls(route.dependant) & SESSION_DEPENDENCIES or _guard_labels(route.dependant))
    ]
    assert cookie_routes == [], f"这些豁免 CSRF 的接口依赖登录会话: {cookie_routes}"
