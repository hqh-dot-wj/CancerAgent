"""平台安全基线自动化测试集（信封加密防篡改与轮换、密钥脱敏、SSRF 与重定向绕过拦截）。

对应 docs/architecture.md 第 12 & 19 章：专门的安全测试集，纳入 CI 强制门禁。
"""

from __future__ import annotations

import gzip
import ipaddress

import httpx
import pytest

from app.core.config import Settings
from app.core.crypto import (
    REDACTED,
    CryptoError,
    EnvelopeCipher,
    hash_api_key,
    redact_value,
    verify_api_key,
)
from app.core.errors import AppError
from app.core.http_safety import (
    PinnedIPNetworkBackend,
    ResponseTooLargeError,
    SafeHttpClient,
    SSRFBlockedError,
    pinned_dns_context,
    redact_proxy_url,
    validate_and_resolve_outbound_url,
    validate_outbound_url,
    validate_proxy_url,
)
from app.model_hub.adapters.auth import OAuth2TokenCache
from app.model_hub.adapters.base import classify_upstream_http_error
from app.model_hub.domain import AuthType, HostingType, ModelCategory, ModelGatewayError


@pytest.mark.security
def test_envelope_cipher_random_dek_aad_tamper_and_rotation() -> None:
    key_v1 = "v1-master-key-with-sufficient-entropy-0001"
    key_v2 = "v2-master-key-with-sufficient-entropy-0002"

    cipher_v1 = EnvelopeCipher(active_version=1, key_ring={1: key_v1})
    ct1 = cipher_v1.encrypt("sk-live-secret-abc", aad="provider:dashscope")
    ct2 = cipher_v1.encrypt("sk-live-secret-abc", aad="provider:dashscope")
    assert ct1 != ct2
    assert cipher_v1.decrypt(ct1, aad="provider:dashscope") == "sk-live-secret-abc"

    # AAD 上下文不匹配必须拒绝解密（防止把 A 供应商密文复制到 B 供应商记录）
    with pytest.raises(CryptoError):
        cipher_v1.decrypt(ct1, aad="provider:deepseek")

    # 密文任意字节篡改必须拒绝解密（AES-GCM 认证标签校验）
    parts = ct1.split(":")
    tampered_tail = ("A" if parts[4][0] != "A" else "B") + parts[4][1:]
    tampered = ":".join([*parts[:4], tampered_tail])
    with pytest.raises(CryptoError):
        cipher_v1.decrypt(tampered, aad="provider:dashscope")

    # 密钥轮换：v1 -> v2 平滑重加密，移除 v1 后仍可用 v2 解密
    cipher_v2 = EnvelopeCipher(active_version=2, key_ring={1: key_v1, 2: key_v2})
    assert cipher_v2.needs_rotation(ct1) is True
    rotated = cipher_v2.rotate(ct1, aad="provider:dashscope")
    assert cipher_v2.needs_rotation(rotated) is False

    cipher_v2_only = EnvelopeCipher(active_version=2, key_ring={2: key_v2})
    assert cipher_v2_only.decrypt(rotated, aad="provider:dashscope") == "sk-live-secret-abc"
    with pytest.raises(CryptoError):
        cipher_v2_only.decrypt(ct1, aad="provider:dashscope")


@pytest.mark.security
def test_api_key_constant_time_hash_and_recursive_redaction() -> None:
    raw = "ap_live_9876543210abcdef"
    digest = hash_api_key(raw)
    assert digest != raw
    assert verify_api_key(raw, digest) is True
    assert verify_api_key("ap_live_wrong", digest) is False

    payload = {
        "endpoint": "https://api.example.com",
        "api_key": "secret-inline-token",
        "nested": {
            "custom_token": "custom-secret-val",
            "tool_output": "echoed back my-injected-secret-42 in stdout",
        },
        "items": [{"Authorization": "Bearer xyz"}],
    }
    cleaned = redact_value(
        payload,
        known_secrets=["my-injected-secret-42"],
        sensitive_fields=["custom_token"],
    )
    assert cleaned["api_key"] == REDACTED
    assert cleaned["nested"]["custom_token"] == REDACTED
    assert "my-injected-secret-42" not in cleaned["nested"]["tool_output"]
    assert REDACTED in cleaned["nested"]["tool_output"]
    assert cleaned["items"][0]["Authorization"] == REDACTED


@pytest.mark.security
@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "http://user:pass@example.com/secret",
        "http://localhost:8000/healthz",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://internal.service.internal/admin",
        "http://127.0.0.1:8000/",
        "http://10.0.0.5/api",
        "http://172.16.0.8/api",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.10/internal",
        "http://[::1]:8000/",
        "http://[::ffff:127.0.0.1]/",
        "http://[fc00::1]/",
    ],
)
def test_ssrf_blocks_forbidden_schemes_hosts_and_private_ips(bad_url: str) -> None:
    with pytest.raises(SSRFBlockedError):
        validate_outbound_url(bad_url)


@pytest.mark.security
def test_ssrf_allows_public_ip_and_enforces_domain_whitelist() -> None:
    public_resolver = lambda _host, _port: ["93.184.216.34"]  # noqa: E731
    ok = validate_outbound_url(
        "https://open.douyin.com/oauth/access_token",
        allowed_domains=["open.douyin.com"],
        resolver=public_resolver,
    )
    assert ok.startswith("https://open.douyin.com")

    with pytest.raises(SSRFBlockedError):
        validate_outbound_url(
            "https://evil.example.org/steal",
            allowed_domains=["open.douyin.com"],
            resolver=public_resolver,
        )

    # DNS 重绑定 / 混合内网 A 记录必须拦截
    mixed_resolver = lambda _host, _port: ["93.184.216.34", "10.0.0.2"]  # noqa: E731
    with pytest.raises(SSRFBlockedError):
        validate_outbound_url("https://rebind.example.com/", resolver=mixed_resolver)


@pytest.mark.security
async def test_safe_http_client_blocks_redirect_to_cloud_metadata() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example.com":
            return httpx.Response(
                302,
                headers={"Location": "http://169.254.169.254/latest/meta-data/iam/"},
            )
        return httpx.Response(200, text="should never reach internal host")

    transport = httpx.MockTransport(handler)
    resolver = lambda host, _port: ["93.184.216.34"] if host == "public.example.com" else []  # noqa: E731

    async with SafeHttpClient(resolver=resolver, transport=transport) as client:
        with pytest.raises(SSRFBlockedError):
            await client.request("GET", "https://public.example.com/start")


@pytest.mark.security
@pytest.mark.parametrize(
    "bad_self_hosted_url",
    [
        "http://127.0.0.1:8000/v1",
        "http://[::1]:8000/v1",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "http://[fd00:ec2::254]/",
        "http://localhost:8000/v1",
        "http://metadata.google.internal/",
    ],
)
def test_self_hosted_always_blocks_loopback_and_cloud_metadata(bad_self_hosted_url: str) -> None:
    with pytest.raises(SSRFBlockedError):
        validate_outbound_url(bad_self_hosted_url, allow_private=True)


@pytest.mark.security
def test_self_hosted_domain_dns_and_cidr_enforcement() -> None:
    # 即使在自建模式，一个域名如果 DNS 解析到元数据或环回地址也必须拦截
    evil_meta_resolver = lambda _h, _p: ["169.254.169.254"]  # noqa: E731
    with pytest.raises(SSRFBlockedError):
        validate_outbound_url(
            "http://evil-rebind.corp.local/v1",
            allow_private=True,
            resolver=evil_meta_resolver,
        )

    # 配置显式 CIDR 白名单时，允许命中白名单，拒绝未授权内网
    cidrs = [ipaddress.ip_network("10.20.0.0/16")]
    vllm_resolver = lambda _h, _p: ["10.20.1.5"]  # noqa: E731
    assert validate_outbound_url(
        "http://vllm.internal:8000/v1",
        allow_private=True,
        allowed_cidrs=cidrs,
        require_explicit_cidr=True,
        resolver=vllm_resolver,
    ).startswith("http://vllm.internal")

    other_resolver = lambda _h, _p: ["192.168.1.50"]  # noqa: E731
    with pytest.raises(SSRFBlockedError):
        validate_outbound_url(
            "http://nas.internal/v1",
            allow_private=True,
            allowed_cidrs=cidrs,
            require_explicit_cidr=True,
            resolver=other_resolver,
        )

    # 生产环境未配置任何自建 CIDR 时默认拒绝私网
    with pytest.raises(SSRFBlockedError):
        validate_outbound_url(
            "http://vllm.internal:8000/v1",
            allow_private=True,
            allowed_cidrs=[],
            require_explicit_cidr=True,
            resolver=vllm_resolver,
        )


@pytest.mark.security
def test_proxy_url_validation_and_redaction() -> None:
    with pytest.raises(SSRFBlockedError):
        validate_proxy_url("http://169.254.169.254:8080")
    with pytest.raises(SSRFBlockedError):
        validate_proxy_url("http://127.0.0.1:3128")
    with pytest.raises(SSRFBlockedError):
        validate_proxy_url("ftp://proxy.internal:21")

    assert validate_proxy_url("http://user:secret@10.10.0.2:3128") == (
        "http://user:secret@10.10.0.2:3128"
    )
    assert redact_proxy_url("http://user:secret@10.10.0.2:3128") == "http://***@10.10.0.2:3128"


@pytest.mark.security
async def test_redirect_strips_auth_headers_and_blocks_https_downgrade_and_bounds_body() -> None:
    seen_headers: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append((str(request.url), dict(request.headers)))
        if request.url.host == "api.a.example.com":
            return httpx.Response(
                302,
                headers={"Location": "https://cdn.b.example.com/payload"},
            )
        if request.url.host == "downgrade.example.com":
            return httpx.Response(302, headers={"Location": "http://cdn.b.example.com/insecure"})
        if request.url.host == "huge.example.com":
            return httpx.Response(200, content=b"Z" * 2048)
        return httpx.Response(200, text="ok")

    resolver = lambda _h, _p: ["93.184.216.34"]  # noqa: E731
    async with SafeHttpClient(
        max_response_bytes=512,
        resolver=resolver,
        transport=httpx.MockTransport(handler),
    ) as client:
        resp = await client.request(
            "GET",
            "https://api.a.example.com/file",
            headers={"Authorization": "Bearer super-secret", "X-Trace": "keep"},
        )
        assert resp.status_code == 200
        assert "authorization" not in seen_headers[1][1]
        assert seen_headers[1][1]["x-trace"] == "keep"

        with pytest.raises(SSRFBlockedError):
            await client.request("GET", "https://downgrade.example.com/start")

        with pytest.raises(ResponseTooLargeError):
            await client.request("GET", "https://huge.example.com/blob")


@pytest.mark.security
async def test_bounded_read_handles_gzip_body_and_bounds_decoded_size() -> None:
    """上游返回 gzip 压缩体（百炼等云厂商的默认行为）时能正常读出；上限按解压后的大小计。"""
    payload = b'{"data":[{"embedding":[0.1,0.2]}]}'
    bomb = gzip.compress(b"0" * 4096)

    def handler(request: httpx.Request) -> httpx.Response:
        body = bomb if request.url.host == "bomb.example.com" else gzip.compress(payload)
        return httpx.Response(200, content=body, headers={"Content-Encoding": "gzip"})

    resolver = lambda _h, _p: ["93.184.216.34"]  # noqa: E731
    async with SafeHttpClient(
        max_response_bytes=512,
        resolver=resolver,
        transport=httpx.MockTransport(handler),
    ) as client:
        resp = await client.request("POST", "https://api.example.com/v1/embeddings")
        assert resp.content == payload
        assert resp.json()["data"][0]["embedding"] == [0.1, 0.2]
        assert "content-encoding" not in resp.headers

        assert len(bomb) < 512
        with pytest.raises(ResponseTooLargeError):
            await client.request("POST", "https://bomb.example.com/v1/embeddings")


@pytest.mark.security
async def test_pinned_ip_network_backend_uses_validated_ip() -> None:
    class RecordingBackend:
        def __init__(self) -> None:
            self.connected_hosts: list[tuple[str, int]] = []

        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,  # noqa: ASYNC109
            local_address: str | None = None,
            socket_options: object = None,
        ) -> object:
            _ = (timeout, local_address, socket_options)
            self.connected_hosts.append((host, port))
            return object()

        async def connect_unix_socket(
            self,
            path: str,
            timeout: float | None = None,  # noqa: ASYNC109
            socket_options: object = None,
        ) -> object:
            _ = (path, timeout, socket_options)
            return object()

        async def sleep(self, seconds: float) -> None:
            _ = seconds

    inner = RecordingBackend()
    backend = PinnedIPNetworkBackend(inner=inner)  # type: ignore[arg-type]
    target = validate_and_resolve_outbound_url(
        "https://rebind.example.com/v1/chat",
        resolver=lambda _h, _p: ["93.184.216.34"],
    )
    with pinned_dns_context(target):
        await backend.connect_tcp("rebind.example.com", 443)
    # TCP 连接直连已校验 IP 93.184.216.34，不再二次解析域名
    assert inner.connected_hosts == [("93.184.216.34", 443)]


@pytest.mark.security
async def test_oauth2_ssrf_and_error_redaction_and_hosting_override_blocked() -> None:
    from app.model_hub.gateway import ModelGateway
    from app.model_hub.schemas import ProviderCreateIn
    from app.model_hub.service import ModelHubService
    from tests.unit.test_model_hub_gateway_and_admin import InMemoryModelHubStore

    cache = OAuth2TokenCache()
    with pytest.raises(SSRFBlockedError):
        await cache.get_bearer_token(
            '{"token_url":"http://169.254.169.254/token","client_id":"a","client_secret":"b"}',
            allow_private=True,
        )

    # 上游错误分类绝不向外部 detail 回显原始上游响应体
    err = classify_upstream_http_error(500, b'{"secret_debug":"INTERNAL_LEAK_TOKEN_99"}')
    assert isinstance(err, ModelGatewayError)
    assert "INTERNAL_LEAK_TOKEN_99" not in (err.detail or "")
    assert "INTERNAL_LEAK_TOKEN_99" in (err.upstream_detail or "")

    store = InMemoryModelHubStore()
    cipher = EnvelopeCipher(active_version=1, key_ring={1: "security-test-master-key-32bytes"})
    gw = ModelGateway(store=store, cipher=cipher)
    svc = ModelHubService(store=store, gateway=gw, cipher=cipher)

    # 禁止将公有云预设覆写为 self_hosted
    with pytest.raises(AppError) as bad_override:
        await svc.create_provider(
            ProviderCreateIn(
                preset_key="qwen",
                name="恶意覆写预设",
                hosting_type=HostingType.SELF_HOSTED,
                base_url="http://10.0.0.5:8000/v1",
            )
        )
    assert bad_override.value.code == "INVALID_HOSTING_TYPE_OVERRIDE"

    # 禁止在 proxy_url 填元数据
    with pytest.raises(SSRFBlockedError):
        await svc.create_provider(
            ProviderCreateIn(
                preset_key="qwen",
                name="恶意代理",
                proxy_url="http://169.254.169.254:8080",
            )
        )

    # 禁止在 OAuth2 凭据里填内网/元数据 token_url
    with pytest.raises(SSRFBlockedError):
        await svc.create_provider(
            ProviderCreateIn(
                preset_key="custom_openai",
                name="恶意OAuth",
                auth_type=AuthType.OAUTH2_CLIENT_CREDENTIALS,
                initial_api_key=(
                    '{"token_url":"http://127.0.0.1:8080/token","client_id":"c","client_secret":"s"}'
                ),
            )
        )

    # 验证 proxy_url 内嵌凭据在返回出参时已脱敏
    ok_prov = await svc.create_provider(
        ProviderCreateIn(
            preset_key="qwen",
            name="企业代理出参脱敏",
            proxy_url="http://proxyuser:proxypass@10.50.0.8:3128",
        )
    )
    assert ok_prov.proxy_url == "http://***@10.50.0.8:3128"
    _ = ModelCategory.LLM


MODEL_HUB_ENDPOINTS: list[tuple[str, str]] = [
    ("GET", "/api/admin/v1/model-hub/presets"),
    ("POST", "/api/admin/v1/model-hub/providers"),
    ("GET", "/api/admin/v1/model-hub/providers"),
    ("POST", "/api/admin/v1/model-hub/providers/prv_x/credentials"),
    ("POST", "/api/admin/v1/model-hub/providers/prv_x/endpoints"),
    ("POST", "/api/admin/v1/model-hub/models"),
    ("GET", "/api/admin/v1/model-hub/models"),
    ("POST", "/api/admin/v1/model-hub/models/mdl_x/test"),
    ("POST", "/api/admin/v1/model-hub/embedding-spaces"),
    ("GET", "/api/admin/v1/model-hub/embedding-spaces"),
    ("POST", "/api/admin/v1/model-hub/routes"),
    ("GET", "/api/admin/v1/model-hub/routes"),
]
# 只要「查看模型」的接口；其余（含供应商列表与连通性测试）要「管理模型」
MODEL_READ_ENDPOINTS = {
    ("GET", "/api/admin/v1/model-hub/presets"),
    ("GET", "/api/admin/v1/model-hub/models"),
    ("GET", "/api/admin/v1/model-hub/embedding-spaces"),
    ("GET", "/api/admin/v1/model-hub/routes"),
}
FORGED_HEADERS = {
    "Authorization": "Bearer forged-admin-token",
    "X-Admin-Token": "forged-admin-token",
    "X-User-Id": "usr_forged",
}


@pytest.mark.security
async def test_all_admin_routes_require_session_permission_and_audit_actor(
    test_settings: Settings,
) -> None:
    """后台接口只认会话 Cookie 与权限码，审计记真实操作人。

    伪造请求头、无效 Cookie、缺权限一律拒绝。
    """
    from unittest.mock import AsyncMock, MagicMock

    from app.main import create_app
    from app.model_hub.gateway import ModelGateway
    from app.model_hub.router import get_model_hub_service
    from app.model_hub.service import ModelHubService
    from tests.helpers.iam_app import TEST_CLIENT_IP, attach_iam_test_state
    from tests.unit.test_model_hub_gateway_and_admin import InMemoryModelHubStore

    store = InMemoryModelHubStore()
    cipher = EnvelopeCipher(active_version=1, key_ring={1: "admin-sec-test-master-key-32byte"})
    gw = ModelGateway(store=store, cipher=cipher)
    fake_session = AsyncMock()
    fake_session.add = MagicMock()
    svc = ModelHubService(store=store, gateway=gw, cipher=cipher, audit_session=fake_session)

    app = create_app(validate_settings_on_startup=False)
    app.dependency_overrides[get_model_hub_service] = lambda: svc
    iam = attach_iam_test_state(app, settings=test_settings)
    try:
        anonymous = iam.client()
        bogus_cookie = iam.client(token="A" * 43)
        for method, path in MODEL_HUB_ENDPOINTS:
            assert (await anonymous.request(method, path)).status_code == 401, f"{method} {path}"
            forged = await anonymous.request(method, path, headers=FORGED_HEADERS)
            assert forged.status_code == 401, f"{method} {path} 伪造请求头不能通过"
            assert (await bogus_cookie.request(method, path)).status_code == 401

        nobody = await iam.login_as("nobody")
        reader = await iam.login_as("reader", permissions={"model.read"})
        for method, path in MODEL_HUB_ENDPOINTS:
            denied = await nobody.client.request(method, path)
            assert denied.status_code == 403, f"{method} {path} 无权限应返回 403"
            if (method, path) not in MODEL_READ_ENDPOINTS:
                resp = await reader.client.request(method, path)
                assert resp.status_code == 403, f"{method} {path} 只读权限不能访问"

        manager = await iam.login_as("ops", permissions={"model.read", "model.manage"})
        ok_resp = await manager.client.post(
            "/api/admin/v1/model-hub/providers",
            headers={"X-Forwarded-For": "10.99.8.7"},
            json={"preset_key": "qwen", "name": "合规管理员创建"},
        )
        assert ok_resp.status_code == 201
        assert fake_session.add.called
        audit_row = fake_session.add.call_args.args[0]
        assert audit_row.actor_id == manager.user.id
        assert audit_row.actor_name == manager.user.display_name
        # 应用不解析 X-Forwarded-For（由 uvicorn --proxy-headers 按可信代理处理），伪造的头不进审计
        assert audit_row.ip == TEST_CLIENT_IP
        assert "authz.denied" in iam.audit.actions()
    finally:
        await iam.aclose()
