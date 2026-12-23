"""工具中心接口的骨架契约：方法和路径、守卫、状态码、请求头。

设计见 docs/design/toolhub-v1.md 第 9 节、executor-v1.md 10.7、store-v1.md 7.7。

改了装饰器或依赖时这里先失败：

- 工具和白名单：读要「查看工具」，写要「管理工具」；工具列表带 action=use、操作列表对能用的人
  另有守卫；
- 仓库：读要「查看工具」，安装、升级、切换版本、立即同步要「安装和升级仓库里的包」；
- 智能体下的绑定和 HTTP 凭据：读要智能体的「查看」，写要「编辑」；
- 新建 201，删除 204，立即同步 202；改设置、换连接、改函数工具的草稿和配置、改包的配置、发布带
  If-Match，新建带 Idempotency-Key。

tests/security/test_iam_route_coverage.py 另外覆盖挂进 main.py 以后的守卫。
"""

from __future__ import annotations

from http import HTTPStatus

import pytest
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts

from app.iam.deps import guard_label
from app.toolhub.router import TOOLHUB_API_PREFIX, router

pytestmark = pytest.mark.unit

READ = "permission:tool.read"
MANAGE = "permission:tool.manage"
INSTALL = "permission:tool.install"
VIEW_AGENT = "resource:agent:view"
EDIT_AGENT = "resource:agent:edit"
# 登录本身的守卫，每个接口都有
LOGIN_LABELS = frozenset({"authenticated", "authenticated:pending"})

TOOL = "/tools/{tool_id}"
OPERATION = "/tools/{tool_id}/operations/{name}"
BINDINGS = "/agents/{agent_id}/tool-bindings"
CREDENTIALS = "/agents/{agent_id}/http-credentials"
FUNCTION = "/tools/{tool_id}/function"
FUNCTION_VERSION = f"{FUNCTION}/versions/{{version_id}}"
PACKAGE = "/tools/{tool_id}/package"
STORE_PACKAGE = "/store/packages/{namespace}/{name}"
STORE_VERSION = f"{STORE_PACKAGE}/versions/{{version}}"

EXPECTED_GUARDS: dict[tuple[str, str], str] = {
    ("GET", "/tools"): "permission:tool.read|action=use",
    ("POST", "/tools/test-connection"): MANAGE,
    ("POST", "/tools"): MANAGE,
    ("GET", TOOL): READ,
    ("PATCH", TOOL): MANAGE,
    ("PUT", f"{TOOL}/connection"): MANAGE,
    ("POST", f"{TOOL}/enable"): MANAGE,
    ("POST", f"{TOOL}/disable"): MANAGE,
    ("DELETE", TOOL): MANAGE,
    ("POST", f"{TOOL}/sync"): MANAGE,
    ("GET", f"{TOOL}/references"): READ,
    # 函数工具（executor-v1.md 10.7）：看代码要「管理工具」，版本列表不带代码
    ("POST", "/tools/functions"): MANAGE,
    ("GET", FUNCTION): MANAGE,
    ("PUT", FUNCTION): MANAGE,
    ("POST", f"{FUNCTION}/analyze"): MANAGE,
    ("POST", f"{FUNCTION}/test"): MANAGE,
    ("POST", f"{FUNCTION}/publish"): MANAGE,
    ("GET", f"{FUNCTION}/versions"): READ,
    ("GET", FUNCTION_VERSION): MANAGE,
    ("POST", f"{FUNCTION_VERSION}/activate"): MANAGE,
    ("PUT", f"{FUNCTION}/config"): MANAGE,
    # 从仓库装的包（store-v1.md 7.7）
    ("POST", "/tools/install"): INSTALL,
    ("GET", PACKAGE): READ,
    ("POST", f"{PACKAGE}/upgrade"): INSTALL,
    ("POST", f"{PACKAGE}/activate"): INSTALL,
    ("PUT", f"{PACKAGE}/config"): MANAGE,
    ("GET", f"{TOOL}/skill"): READ,
    ("GET", f"{TOOL}/skill/file"): READ,
    ("GET", "/store/status"): READ,
    ("POST", "/store/sync"): INSTALL,
    ("GET", "/store/packages"): READ,
    ("GET", STORE_PACKAGE): READ,
    ("GET", STORE_VERSION): READ,
    ("GET", f"{STORE_VERSION}/readme"): READ,
    ("GET", f"{STORE_VERSION}/icon"): READ,
    ("GET", f"{TOOL}/operations"): "permission:tool.read|resource:tool:use",
    ("GET", f"{TOOL}/catalog"): MANAGE,
    ("GET", OPERATION): MANAGE,
    ("PATCH", OPERATION): MANAGE,
    ("POST", f"{OPERATION}/approve"): MANAGE,
    ("GET", BINDINGS): VIEW_AGENT,
    ("POST", BINDINGS): EDIT_AGENT,
    ("PATCH", f"{BINDINGS}/{{binding_id}}"): EDIT_AGENT,
    ("DELETE", f"{BINDINGS}/{{binding_id}}"): EDIT_AGENT,
    ("GET", CREDENTIALS): VIEW_AGENT,
    ("POST", CREDENTIALS): EDIT_AGENT,
    ("PATCH", f"{CREDENTIALS}/{{credential_id}}"): EDIT_AGENT,
    ("DELETE", f"{CREDENTIALS}/{{credential_id}}"): EDIT_AGENT,
    ("POST", "/agents/{agent_id}/http-targets/check"): EDIT_AGENT,
    ("GET", "/egress-rules"): READ,
    ("POST", "/egress-rules"): MANAGE,
    ("PATCH", "/egress-rules/{rule_id}"): MANAGE,
    ("DELETE", "/egress-rules/{rule_id}"): MANAGE,
}
CREATES = frozenset(
    {
        ("POST", "/tools"),
        ("POST", "/tools/functions"),
        ("POST", "/tools/install"),
        ("POST", BINDINGS),
        ("POST", CREDENTIALS),
        ("POST", "/egress-rules"),
    }
)
ACCEPTED = frozenset({("POST", "/store/sync")})
IF_MATCH = frozenset(
    {
        ("PATCH", TOOL),
        ("PUT", f"{TOOL}/connection"),
        ("PUT", FUNCTION),
        ("POST", f"{FUNCTION}/publish"),
        ("PUT", f"{FUNCTION}/config"),
        ("PUT", f"{PACKAGE}/config"),
        ("PATCH", f"{BINDINGS}/{{binding_id}}"),
        ("PATCH", f"{CREDENTIALS}/{{credential_id}}"),
        ("PATCH", "/egress-rules/{rule_id}"),
    }
)


def _labels(dependant: Dependant) -> set[str]:
    labels: set[str] = set()
    pending = [dependant]
    while pending:
        current = pending.pop()
        label = guard_label(current.call) if current.call is not None else None
        if label is not None:
            labels.add(label)
        pending.extend(current.dependencies)
    return labels - LOGIN_LABELS


def _routes() -> dict[tuple[str, str], tuple[APIRoute, Dependant]]:
    app = FastAPI()
    app.include_router(router)
    routes: dict[tuple[str, str], tuple[APIRoute, Dependant]] = {}
    for ctx in iter_route_contexts(app.routes):
        route = ctx.original_route
        if not isinstance(route, APIRoute):
            continue
        path = (ctx.path or "").removeprefix(TOOLHUB_API_PREFIX)
        for method in ctx.methods or ():
            routes[(method, path)] = (route, ctx.dependant)
    return routes


def test_routes_and_guards() -> None:
    routes = _routes()
    assert set(routes) == set(EXPECTED_GUARDS)
    guards = {key: _labels(dependant) for key, (_, dependant) in routes.items()}
    assert guards == {key: {label} for key, label in EXPECTED_GUARDS.items()}


def test_status_codes_and_headers() -> None:
    for key, (route, dependant) in _routes().items():
        method, _ = key
        headers = {param.alias for param in dependant.header_params}
        expected_status = {"DELETE": HTTPStatus.NO_CONTENT}.get(method, HTTPStatus.OK)
        if key in CREATES:
            expected_status = HTTPStatus.CREATED
        if key in ACCEPTED:
            expected_status = HTTPStatus.ACCEPTED
        assert (route.status_code or HTTPStatus.OK) == expected_status, key
        assert ("Idempotency-Key" in headers) == (key in CREATES), key
        assert ("If-Match" in headers) == (key in IF_MATCH), key
        if method == "DELETE":
            assert route.response_model is None, key
