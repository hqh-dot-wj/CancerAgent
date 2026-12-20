"""CSRF 防护：纯 ASGI 中间件（设计 3.4）。

会话 Cookie 已是 SameSite=Strict，这里再叠两层：
1. 来源：有 Sec-Fetch-Site 时必须是 same-origin；老浏览器没有它时看 Origin，
   必须在允许列表里或等于请求自身的 origin（由 Host 与 scheme 推出）。
   两者都没有（非浏览器客户端）时不看来源。
2. 自定义请求头 X-Requested-With：跨源请求带它必须先过 CORS 预检，表单与简单请求带不上。

只对 protected_prefix 下、非豁免前缀的 POST / PUT / PATCH / DELETE 生效。
只读请求头，不读请求体、不包装 receive / send：SSE 流式响应与 websocket 原样透传。
"""

from __future__ import annotations

from collections.abc import Iterable
from http import HTTPStatus

from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import PROBLEM_MEDIA_TYPE, ProblemDetail
from app.core.logging import request_id_var

CSRF_ERROR_CODE = "CSRF_REJECTED"
CSRF_ERROR_TITLE = "请求来源校验失败"
CSRF_CHECKED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# 不做 CSRF 检查的前缀：只能放不靠 Cookie 会话认证的接口（如签名回调），由安全测试守住
CSRF_EXEMPT_PREFIXES = ("/api/open/",)

_SAME_ORIGIN = "same-origin"
_DEFAULT_PORTS = {"http": "80", "https": "443"}
# 写进允许列表也不生效：null 是沙箱 iframe、file:// 等不透明来源，* 会让校验形同虚设
_NEVER_ALLOWED_ORIGINS = frozenset({"null", "*"})


def normalize_origin(raw: str) -> str:
    """转小写、去尾部斜杠和默认端口，与浏览器发送的 Origin 写法对齐后再比较。"""
    value = raw.strip().lower().rstrip("/")
    scheme, sep, rest = value.partition("://")
    default_port = _DEFAULT_PORTS.get(scheme)
    if sep and default_port:
        return f"{scheme}://{rest.removesuffix(f':{default_port}')}"
    return value


def _non_blank(values: Iterable[str]) -> tuple[str, ...]:
    """配置防呆，两种写错都会让校验失效。

    单个字符串按一项处理（否则被拆成单个字符，"/" 成了豁免前缀）；空白项丢弃（空前缀豁免一切）。
    """
    items = (values,) if isinstance(values, str) else tuple(values)
    return tuple(value for value in items if value.strip())


def _route_path(scope: Scope) -> str:
    """去掉挂载前缀 root_path，与 Starlette 路由匹配用的路径一致。"""
    path = str(scope.get("path", ""))
    root_path = str(scope.get("root_path", ""))
    if not root_path or not path.startswith(root_path):
        return path
    rest = path[len(root_path) :]
    return rest if not rest or rest.startswith("/") else path


def _joined(headers: Headers, name: str) -> str | None:
    # 同名头出现多次时合并，不会因为只看其中一个而放行
    values = headers.getlist(name)
    return ",".join(values) if values else None


def _own_origin(scope: Scope, headers: Headers) -> str | None:
    host = headers.get("host")
    if not host:
        return None
    return normalize_origin(f"{scope.get('scheme', 'http')}://{host}")


def _rejection(scope: Scope, detail: str) -> Response:
    body = ProblemDetail(
        title=CSRF_ERROR_TITLE,
        status=HTTPStatus.FORBIDDEN,
        detail=detail,
        instance=str(scope.get("path", "")),
        code=CSRF_ERROR_CODE,
        request_id=request_id_var.get() or None,
    )
    return Response(
        content=body.model_dump_json(exclude_none=True),
        status_code=HTTPStatus.FORBIDDEN,
        media_type=PROBLEM_MEDIA_TYPE,
    )


class CSRFMiddleware:
    """不满足来源规则的写请求返回 403 CSRF_REJECTED（problem JSON），其余原样透传。"""

    def __init__(
        self,
        app: ASGIApp,
        *,
        allowed_origins: Iterable[str],
        protected_prefix: str = "/api/",
        exempt_prefixes: Iterable[str] = CSRF_EXEMPT_PREFIXES,
    ) -> None:
        self.app = app
        normalized = {normalize_origin(origin) for origin in _non_blank(allowed_origins)}
        self._allowed_origins = frozenset(normalized - _NEVER_ALLOWED_ORIGINS)
        self._protected_prefix = protected_prefix
        self._exempt_prefixes = _non_blank(exempt_prefixes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._is_checked(scope):
            await self.app(scope, receive, send)
            return
        detail = self._violation(scope)
        if detail is None:
            await self.app(scope, receive, send)
            return
        await _rejection(scope, detail)(scope, receive, send)

    def _is_checked(self, scope: Scope) -> bool:
        if str(scope.get("method", "")).upper() not in CSRF_CHECKED_METHODS:
            return False
        path = _route_path(scope)
        return path.startswith(self._protected_prefix) and not path.startswith(
            self._exempt_prefixes
        )

    def _violation(self, scope: Scope) -> str | None:
        """返回拒绝原因；通过返回 None。"""
        headers = Headers(scope=scope)
        fetch_site = _joined(headers, "sec-fetch-site")
        if fetch_site is not None:
            if fetch_site.strip().lower() != _SAME_ORIGIN:
                return "不接受跨站发起的请求"
        else:
            origin = _joined(headers, "origin")
            if origin is not None and not self._origin_allowed(origin, scope, headers):
                return "请求来源不在允许列表中"
        if not (headers.get("x-requested-with") or "").strip():
            return "缺少 X-Requested-With 请求头"
        return None

    def _origin_allowed(self, origin: str, scope: Scope, headers: Headers) -> bool:
        candidate = normalize_origin(origin)
        return candidate in self._allowed_origins or candidate == _own_origin(scope, headers)
