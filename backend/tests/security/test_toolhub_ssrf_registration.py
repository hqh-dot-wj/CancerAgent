"""注册与连接测试的 SSRF 防护（docs/design/toolhub-v1.md 2.5、3.3、13）。

地址用 B2 的 TargetChecker 真实校验（只换掉 DNS 解析）；被拒的在建连之前就
400 TOOL_URL_NOT_ALLOWED，
失败审计和响应里都没有完整地址。跨源重定向不跟随；解析之后换 IP（DNS 重绑定）也没用：
建连只用校验时的 IP（PinnedTransport，见 tests/unit/toolhub/test_toolhub_transport.py）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from http import HTTPStatus

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.toolhub.admin.tools_connect import DiscoveryError, connection_from_input, discover
from app.toolhub.execution import egress
from app.toolhub.schemas.tools import NoAuthIn
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_mcp_server import FakeMcpServer, Rule, loopback_target

pytestmark = pytest.mark.security

TOOLS = f"{API}/tools"
TEST_CONNECTION = f"{TOOLS}/test-connection"
SECRET = "query-secret-0123456789"
PUBLIC_IP = "93.184.215.14"  # 公网地址（只做校验，不会真的连）
HASH = "a" * 64


class FakeDns:
    def __init__(self, answers: dict[str, list[str]]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    async def __call__(self, host: str, port: int) -> Sequence[str]:
        self.asked.append(host)
        return self.answers.get(host, [])


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> FakeDns:
    fake = FakeDns(
        {
            "mcp.example.com": [PUBLIC_IP],
            "internal.example.com": ["10.0.0.5"],
            "mixed.example.com": [PUBLIC_IP, "127.0.0.1"],
            "rebind.example.com": ["169.254.169.254"],
            "v6.example.com": ["::ffff:127.0.0.1"],
        }
    )
    checker = egress.TargetChecker(resolver=fake)
    monkeypatch.setattr(egress, "check_target_url", checker.check)
    return fake


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    async with build_toolhub_admin_app(test_settings) as built:
        yield built


@pytest.fixture
async def admin(harness: ToolhubAdminApp) -> LoggedIn:
    return await harness.iam.login_as("admin", permissions=("tool.read", "tool.manage"))


BLOCKED = [
    "https://127.0.0.1/mcp",
    "https://localhost/mcp",
    "https://localhost./mcp",
    "https://sub.localhost/mcp",
    "https://[::1]/mcp",
    "https://[::ffff:127.0.0.1]/mcp",
    "https://169.254.169.254/latest/meta-data",
    "https://metadata.google.internal/computeMetadata/v1",
    "https://2130706433/mcp",
    "https://0177.0.0.1/mcp",
    "https://0x7f.0.0.1/mcp",
    "https://10.0.0.8/mcp",
    "https://192.168.1.10/mcp",
    "https://[fd00::1]/mcp",
    "https://0.0.0.0/mcp",
    "https://internal.example.com/mcp",
    "https://mixed.example.com/mcp",
    "https://rebind.example.com/mcp",
    "https://v6.example.com/mcp",
    "https://unknown.example.com/mcp",
    "https://user:pass@mcp.example.com/mcp",
    "http://mcp.example.com/mcp",
    "ftp://mcp.example.com/mcp",
    "file:///etc/passwd",
    "https://mcp.example.com/mcp#frag",
]


@pytest.mark.parametrize("url", BLOCKED)
async def test_connection_test_rejects_restricted_targets(
    admin: LoggedIn, dns: FakeDns, url: str
) -> None:
    server_url = f"{url}?key={SECRET}" if "#" not in url else url
    response = await admin.client.post(
        TEST_CONNECTION, json={"server_url": server_url, "auth": {"kind": "none"}}
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST, (url, response.text)
    assert response.json()["code"] == "TOOL_URL_NOT_ALLOWED"
    assert SECRET not in response.text


@pytest.mark.parametrize(
    "url", ["https://169.254.169.254/latest", "https://internal.example.com/mcp"]
)
async def test_registration_rejects_restricted_targets_and_audits_without_the_url(
    harness: ToolhubAdminApp, admin: LoggedIn, dns: FakeDns, url: str
) -> None:
    body = {
        "name": "内网服务",
        "server_url": f"{url}?key={SECRET}",
        "auth": {"kind": "none"},
        "operations": [
            {"name": "x", "definition_hash": HASH, "enabled": True, "side_effect": True}
        ],
    }
    response = await admin.client.post(TOOLS, json=body)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "TOOL_URL_NOT_ALLOWED"
    rows = [row for row in harness.audit.detached_rows if row.action == "toolhub.tool.register"]
    assert [row.error_code for row in rows] == ["TOOL_URL_NOT_ALLOWED"]
    assert SECRET not in str(rows[0].summary)


async def test_a_public_name_is_resolved_once_and_pinned(
    dns: FakeDns, test_settings: Settings
) -> None:
    target = await egress.check_target_url("https://mcp.example.com/mcp", test_settings)
    assert target.resolved_ips == (PUBLIC_IP,)
    dns.answers["mcp.example.com"] = ["127.0.0.1"]  # 校验之后换成内网：钉住的仍是校验时的 IP
    assert target.resolved_ips == (PUBLIC_IP,)


async def test_cross_origin_redirect_during_discovery_is_not_followed(
    test_settings: Settings,
) -> None:
    location = b"http://169.254.169.254/latest/meta-data/iam"
    async with FakeMcpServer() as fake:
        fake.rules.append(Rule(status=307, headers=[(b"location", location)]))
        connection = connection_from_input(SecretStr(fake.url), NoAuthIn(kind="none"))
        with pytest.raises(DiscoveryError) as caught:
            await discover(connection, test_settings, target=loopback_target(fake.url))
        posted = [request for request in fake.requests if request.http_method == "POST"]
    assert "169.254" not in str(caught.value)
    assert all(request.headers.get("host", "").startswith("127.0.0.1") for request in posted)
