"""平台出口拒绝 executor 的地址（docs/design/executor-v1.md 8.2、13.5）。

HTTP 请求节点（发布时和运行时）和 MCP 工具（注册、调用）都访问不到 executor：主机名等于
EXECUTOR_BASE_URL 的主机（不论端口、大小写、末尾的点），或者解析出的 IP 里有 executor 的 IP
（别名、IP 字面量、IPv4 映射），都拒绝；TOOLHUB_PRIVATE_CIDRS 放行了它所在的网段也一样。
executor 的主机名解析不到时只比主机名；开发环境的 localhost 本来就拒绝，不多解析一次。
"""

from __future__ import annotations

from collections.abc import Sequence

import httpx
import pytest

from app.core.config import Settings
from app.toolhub.execution import egress
from app.toolhub.execution.egress import REASON_HOST, TargetChecker, TargetNotAllowedError
from app.toolhub.service import HttpCall
from tests.helpers.toolhub_execution_fakes import PUBLIC_IP, build_harness, resolving

pytestmark = pytest.mark.security

EXECUTOR_IP = "10.0.8.2"
INTERNAL = "不能访问平台内部的服务"
DNS = {
    "executor.internal": [EXECUTOR_IP],
    "alias.example.com": [EXECUTOR_IP],
    "both.example.com": ["10.0.9.9", EXECUTOR_IP],
    "mapped.example.com": [f"::ffff:{EXECUTOR_IP}"],
    "intranet.example.com": ["10.0.9.9"],
    "api.example.com": [PUBLIC_IP],
}
REFUSED = [
    "https://executor.internal:8443/v1/executions",
    "https://executor.internal/",
    "https://EXECUTOR.Internal.:8443/x",
    "http://executor.internal:80/x",
    "https://alias.example.com/x",
    "https://both.example.com/x",
    "https://mapped.example.com/x",
    f"https://{EXECUTOR_IP}:8443/v1/executions",
    f"https://[::ffff:{EXECUTOR_IP}]/x",
]


@pytest.fixture
def settings(test_settings: Settings) -> Settings:
    """executor 在放行的内网网段里：只按网段放行时它是访问得到的。"""
    return test_settings.model_copy(
        update={
            "executor_base_url": "https://executor.internal:8443",
            "toolhub_private_cidrs": "10.0.0.0/8",
            "toolhub_allowed_ports": "443,80,8443",
        }
    )


class RecordingResolver:
    def __init__(self, table: dict[str, list[str]]) -> None:
        self.table = table
        self.calls: list[str] = []

    async def __call__(self, host: str, _port: int) -> Sequence[str]:
        self.calls.append(host)
        if host not in self.table:
            raise OSError("no such host")
        return self.table[host]


@pytest.mark.parametrize("url", REFUSED)
async def test_the_executor_is_refused_by_name_and_by_address(settings: Settings, url: str) -> None:
    with pytest.raises(TargetNotAllowedError) as exc_info:
        await TargetChecker(resolver=RecordingResolver(DNS)).check(url, settings)
    assert exc_info.value.reason == REASON_HOST
    assert EXECUTOR_IP not in str(exc_info.value)
    assert "executor.internal" not in str(exc_info.value)


@pytest.mark.parametrize("url", ["https://intranet.example.com/x", "https://api.example.com/x"])
async def test_other_targets_still_pass(settings: Settings, url: str) -> None:
    target = await TargetChecker(resolver=RecordingResolver(DNS)).check(url, settings)
    assert target.resolved_ips


async def test_the_executor_name_is_refused_without_resolving(settings: Settings) -> None:
    for url in REFUSED[:4]:
        with pytest.raises(TargetNotAllowedError):
            egress.static_check(url, settings)


async def test_an_executor_ip_literal_is_compared_directly(settings: Settings) -> None:
    by_ip = settings.model_copy(update={"executor_base_url": f"https://{EXECUTOR_IP}:8443"})
    resolver = RecordingResolver(DNS)
    checker = TargetChecker(resolver=resolver)
    for url in (f"https://{EXECUTOR_IP}/", "https://alias.example.com/x"):
        with pytest.raises(TargetNotAllowedError):
            await checker.check(url, by_ip)
    assert resolver.calls == ["alias.example.com"]
    assert (await checker.check("https://intranet.example.com/x", by_ip)).resolved_ips


async def test_an_unresolvable_executor_name_falls_back_to_the_name(settings: Settings) -> None:
    table = {name: ips for name, ips in DNS.items() if name != "executor.internal"}
    checker = TargetChecker(resolver=RecordingResolver(table))
    with pytest.raises(TargetNotAllowedError):
        await checker.check("https://executor.internal/", settings)
    # 只比主机名：靠出口代理的拒绝名单兜底
    assert (await checker.check("https://alias.example.com/x", settings)).resolved_ips


async def test_a_local_executor_adds_no_lookups(test_settings: Settings) -> None:
    resolver = RecordingResolver(DNS)
    target = await TargetChecker(resolver=resolver).check(
        "https://api.example.com/x", test_settings
    )
    assert target.resolved_ips == (PUBLIC_IP,)
    assert resolver.calls == ["api.example.com"]


# ---------------------------------------------------------------- 经 toolhub 的门面


def _call(url: str) -> HttpCall:
    return HttpCall(
        method="POST",
        url=url,
        query=(),
        headers=(),
        body=b"{}",
        body_kind="json",
        credential_id=None,
        timeout_ms=10_000,
    )


@pytest.mark.parametrize("url", REFUSED)
async def test_the_http_request_node_cannot_reach_the_executor(
    settings: Settings, url: str
) -> None:
    sent: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    harness = build_harness(
        settings, transport=httpx.MockTransport(record), target_check=resolving(DNS)
    )
    for host in ("executor.internal", "*.example.com", EXECUTOR_IP, f"::ffff:{EXECUTOR_IP}"):
        for scheme, port in (("https", 443), ("https", 8443), ("http", 80)):
            harness.world.add_rule(host, scheme=scheme, port=port)

    result = await harness.service.http_request(_call(url), harness.ctx())

    assert (result.status, result.error_code) == ("failed", "HTTP_TARGET_NOT_ALLOWED")
    # 白名单放行了，拦下它的是 executor 的检查
    assert result.error_message == INTERNAL
    assert sent == []
    control = await harness.service.http_request(
        _call("https://intranet.example.com/x"), harness.ctx()
    )
    assert control.status == "succeeded"


@pytest.mark.parametrize(
    ("executor", "template"),
    [
        ("https://executor.internal:8443", "https://executor.internal:8443/v1/{{#start.query#}}"),
        ("https://executor.internal:8443", "https://Executor.Internal/{{#start.query#}}"),
        (f"https://{EXECUTOR_IP}:8443", f"https://{EXECUTOR_IP}:8443/{{{{#start.query#}}}}"),
    ],
)
async def test_publishing_refuses_the_executor(
    settings: Settings, executor: str, template: str
) -> None:
    harness = build_harness(settings.model_copy(update={"executor_base_url": executor}))
    for host in ("executor.internal", EXECUTOR_IP):
        harness.world.add_rule(host, port=8443)
        harness.world.add_rule(host)
    assert await harness.service.check_http_target(template) == "HTTP_TARGET_NOT_ALLOWED"


async def test_publishing_does_not_resolve_names(settings: Settings) -> None:
    """发布时不解析域名：executor 配的是域名、节点写的是它的 IP，到运行时才拦下。"""
    harness = build_harness(settings, target_check=resolving(DNS))
    harness.world.add_rule(EXECUTOR_IP, port=8443)
    url = f"https://{EXECUTOR_IP}:8443/v1/executions"
    assert await harness.service.check_http_target(url) is None
    result = await harness.service.http_request(_call(url), harness.ctx())
    assert (result.error_code, result.error_message) == ("HTTP_TARGET_NOT_ALLOWED", INTERNAL)


async def test_an_mcp_tool_on_the_executor_is_never_called(settings: Settings) -> None:
    harness = build_harness(settings, target_check=resolving(DNS))
    tool = harness.world.add_tool(
        url="https://alias.example.com/mcp", server_origin="https://alias.example.com:443"
    )
    harness.world.add_operation(tool, "search")
    binding = harness.world.add_binding(tool, operations=["search"])

    result = await harness.service.call_operation(binding.id, "search", {}, harness.ctx())

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert (result.error_message or "").endswith(INTERNAL)
    assert harness.caller.calls == []


async def test_registering_an_mcp_server_on_the_executor_is_refused(settings: Settings) -> None:
    """注册、换连接用的 check_target_url：IP 字面量不解析，直接比。"""
    by_ip = settings.model_copy(update={"executor_base_url": f"https://{EXECUTOR_IP}:8443"})
    with pytest.raises(TargetNotAllowedError):
        await egress.check_target_url(f"https://{EXECUTOR_IP}:8443/mcp", by_ip)
