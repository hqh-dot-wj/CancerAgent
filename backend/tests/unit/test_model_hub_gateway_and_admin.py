"""模型网关核心编排、多 Key 冷却秒切、双向动态升降级、自建集群治理与后台管理 REST API 测试。"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from typing import Any

import httpx
import pytest

from app.core.cache import CacheClient
from app.core.config import Settings
from app.core.crypto import EnvelopeCipher
from app.core.http_safety import SSRFBlockedError
from app.core.utils.json_util import loads
from app.main import create_app
from app.model_hub.domain import (
    AttributionContext,
    CanonicalMessage,
    ChatRequest,
    CredentialStatus,
    DataResidency,
    EmbeddingDimensionMismatchError,
    EmbedInputKind,
    EmbedRequest,
    ImagePart,
    ModelCapability,
    ModelCategory,
    ModelGatewayError,
    ModelTier,
    ResponseFormatConfig,
    SovereigntyViolationError,
    UsageLogRecord,
)
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    EmbeddingSpaceSnapshot,
    EndpointSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.gateway import ModelGateway
from app.model_hub.router import get_model_hub_service
from app.model_hub.routing import CredentialPoolManager, SelfHostedClusterManager
from app.model_hub.schemas import (
    CredentialCreateIn,
    ModelCreateIn,
    ModelRouteCreateIn,
    ProviderCreateIn,
)
from app.model_hub.service import ModelHubService
from tests.helpers.iam_app import attach_iam_test_state


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


class FakeAsyncCacheRedis:
    def __init__(self) -> None:
        self._kv: dict[str, str] = {}

    async def get(self, name: str) -> str | None:
        return self._kv.get(name)

    async def set(self, name: str, value: str, *, ex: int | None = None) -> bool:
        _ = ex
        self._kv[name] = value
        return True

    async def delete(self, *names: str) -> int:
        removed = 0
        for n in names:
            if n in self._kv:
                del self._kv[n]
                removed += 1
        return removed


class FakeStorageFetcher:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self._blobs = blobs

    async def get_bytes(self, key: str) -> bytes:
        return self._blobs[key]


class InMemoryModelHubStore:
    """实现 ModelHubAdminStore Protocol 的内存存储，用于零外部依赖全链路验证。"""

    def __init__(self) -> None:
        self.providers: dict[str, ProviderSnapshot] = {}
        self.models: dict[str, ModelSnapshot] = {}
        self.spaces: dict[int, EmbeddingSpaceSnapshot] = {}
        self.routes: dict[str, RouteGroupSnapshot] = {}
        self.usage_logs: list[UsageLogRecord] = []
        self._space_seq = 0

    async def get_model(self, model_id: str) -> ModelSnapshot | None:
        return self.models.get(model_id)

    async def get_models_by_ids(self, model_ids: Sequence[str]) -> dict[str, ModelSnapshot]:
        return {mid: self.models[mid] for mid in model_ids if mid in self.models}

    async def list_models_by_name(
        self,
        model_name: str,
        category: ModelCategory,
    ) -> list[ModelSnapshot]:
        return [
            m for m in self.models.values() if m.model_name == model_name and m.category == category
        ]

    async def get_provider(self, provider_id: str) -> ProviderSnapshot | None:
        return self.providers.get(provider_id)

    async def get_providers_by_ids(
        self, provider_ids: Sequence[str]
    ) -> dict[str, ProviderSnapshot]:
        return {pid: self.providers[pid] for pid in provider_ids if pid in self.providers}

    async def get_route_by_alias(self, alias: str) -> RouteGroupSnapshot | None:
        return self.routes.get(alias)

    async def get_embedding_space(self, space_id: int) -> EmbeddingSpaceSnapshot | None:
        return self.spaces.get(space_id)

    async def mark_credential_cooldown(
        self,
        credential_id: str,
        *,
        status: CredentialStatus,
        cooldown_until: datetime | None,
        error_message: str,
    ) -> None:
        _ = error_message
        for pid, prov in list(self.providers.items()):
            updated_creds: list[CredentialSnapshot] = []
            changed = False
            for c in prov.credentials:
                if c.id == credential_id:
                    changed = True
                    updated_creds.append(
                        dataclasses.replace(c, status=status, cooldown_until=cooldown_until)
                    )
                else:
                    updated_creds.append(c)
            if changed:
                self.providers[pid] = dataclasses.replace(
                    prov,
                    credentials=tuple(updated_creds),
                )

    async def reset_credential_status(self, credential_id: str) -> None:
        # 与 SQL 仓储一致：管理员停用的凭据不复位
        for pid, prov in list(self.providers.items()):
            creds = tuple(
                dataclasses.replace(c, status=CredentialStatus.ENABLED, cooldown_until=None)
                if c.id == credential_id and c.status != CredentialStatus.DISABLED
                else c
                for c in prov.credentials
            )
            self.providers[pid] = dataclasses.replace(prov, credentials=creds)

    async def record_usage(self, entry: UsageLogRecord) -> None:
        # 与 SQL 仓储一致：同一个幂等键只记一行
        key = entry.idempotency_key
        if key is not None and any(e.idempotency_key == key for e in self.usage_logs):
            return
        self.usage_logs.append(entry)

    async def create_provider(self, provider: ProviderSnapshot) -> ProviderSnapshot:
        self.providers[provider.id] = provider
        return provider

    async def list_providers(self) -> list[ProviderSnapshot]:
        return list(self.providers.values())

    async def add_credential(self, credential: CredentialSnapshot) -> CredentialSnapshot:
        prov = self.providers[credential.provider_id]
        self.providers[prov.id] = dataclasses.replace(
            prov,
            credentials=(*prov.credentials, credential),
        )
        return credential

    async def add_endpoint(self, endpoint: EndpointSnapshot) -> EndpointSnapshot:
        prov = self.providers[endpoint.provider_id]
        self.providers[prov.id] = dataclasses.replace(
            prov,
            endpoints=(*prov.endpoints, endpoint),
        )
        return endpoint

    async def create_model(self, model: ModelSnapshot) -> ModelSnapshot:
        self.models[model.id] = model
        return model

    async def list_models(self, *, category: str | None = None) -> list[ModelSnapshot]:
        if category is None:
            return list(self.models.values())
        return [m for m in self.models.values() if m.category.value == category]

    async def create_embedding_space(
        self,
        *,
        name: str,
        model_id: str,
        model_version: str,
        dims: int,
        input_format: str,
        vector_type: str,
    ) -> EmbeddingSpaceSnapshot:
        self._space_seq += 1
        snap = EmbeddingSpaceSnapshot(
            id=self._space_seq,
            name=name,
            model_id=model_id,
            model_version=model_version,
            dims=dims,
            input_format=input_format,
            vector_type=vector_type,
        )
        self.spaces[snap.id] = snap
        return snap

    async def list_embedding_spaces(self) -> list[EmbeddingSpaceSnapshot]:
        return list(self.spaces.values())

    async def create_route(
        self,
        route: RouteGroupSnapshot,
        *,
        description: str | None = None,
    ) -> RouteGroupSnapshot:
        _ = description
        self.routes[route.alias] = route
        return route

    async def list_routes(self) -> list[RouteGroupSnapshot]:
        return list(self.routes.values())


def _new_cipher() -> EnvelopeCipher:
    return EnvelopeCipher(active_version=1, key_ring={1: "unit-test-master-secret-key-32bytes"})


@pytest.mark.unit
async def test_multi_key_cooldown_failover_in_sync_and_stream() -> None:
    """单供应商双 Key：Key 1 遇 429/401 自动摘除冷却并毫秒级秒切 Key 2（覆盖同步与流式）。"""
    store = InMemoryModelHubStore()
    cipher = _new_cipher()
    key_pool = CredentialPoolManager()

    seen_auth_headers: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization", "")
        seen_auth_headers.append(auth)
        if "sk-bad-429" in auth:
            return httpx.Response(
                429,
                headers={"retry-after": "30"},
                json={"error": {"message": "Rate limit reached"}},
            )
        if "accept" in request.headers and "text/event-stream" in request.headers["accept"]:
            sse = (
                'data: {"choices":[{"delta":{"content":"备用Key流式回复"},'
                '"finish_reason":"stop"}],'
                '"usage":{"prompt_tokens":8,"completion_tokens":5}}\n\ndata: [DONE]\n\n'
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse.encode("utf-8"),
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "备用Key成功回复"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 5},
            },
        )

    gateway = ModelGateway(
        store=store,
        cipher=cipher,
        key_pool=key_pool,
        host_resolver=_public_resolver,
        transport_override=httpx.MockTransport(_handler),
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=cipher)

    prov = await svc.create_provider(
        ProviderCreateIn(
            preset_key="deepseek",
            name="DeepSeek生产池",
            initial_api_key="sk-bad-429-primary",
        )
    )
    cred2 = await svc.add_credential(
        prov.id,
        CredentialCreateIn(label="backup", api_key="sk-good-backup-002", priority=1),
    )
    mdl = await svc.create_model(
        ModelCreateIn(
            provider_id=prov.id,
            category=ModelCategory.LLM,
            model_name="deepseek-chat",
            display_name="DeepSeek V3",
            capabilities=[ModelCapability.TEXT, ModelCapability.STREAMING],
        )
    )

    # 第 1 次调用：Key 1 返回 429 -> 自动冷却并切 Key 2 成功
    resp = await svc.chat(
        ChatRequest(model_or_route=mdl.id, messages=(CanonicalMessage.user("你好"),))
    )
    assert resp.text == "备用Key成功回复"
    assert resp.route_trace.transition == "key_failover"
    assert resp.route_trace.credential_id == cred2.id
    assert resp.route_trace.attempts == 2

    # 429 是模型级冷却：凭据行不写，Key 池里 Key 1 只对这个模型摘除
    prov_snap = await store.get_provider(prov.id)
    assert prov_snap is not None
    assert prov_snap.credentials[0].status == CredentialStatus.ENABLED
    for_model = key_pool.select_ordered_credentials(prov_snap, model_id=mdl.id)
    assert [c.id for c in for_model if c is not None] == [cred2.id]
    assert len(key_pool.select_ordered_credentials(prov_snap)) == 2

    # 第 2 次流式调用：冷却期内自动跳过坏 Key 1，直接命中健康 Key 2
    seen_auth_headers.clear()
    chunks = [
        ev.text_delta
        async for ev in svc.chat_stream(
            ChatRequest(model_or_route=mdl.id, messages=(CanonicalMessage.user("流式测试"),))
        )
        if ev.kind == "text.delta"
    ]
    assert "".join(chunks) == "备用Key流式回复"
    assert len(seen_auth_headers) == 1
    assert "sk-good-backup-002" in seen_auth_headers[0]


@pytest.mark.unit
async def test_stream_ttft_timeout_fallback_vs_mid_stream_abort_guard() -> None:
    """流式首包铁律：首包前 TTFT 超时可无感降级备用模型；已吐出首个 delta 后报错严禁静默切模型。"""
    store = InMemoryModelHubStore()
    cipher = _new_cipher()

    class StreamScenarioTransport(httpx.AsyncBaseTransport):
        def __init__(self, *, mode: str) -> None:
            self.mode = mode

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            body = loads(request.content)
            model_name = body["model"]

            if self.mode == "ttft_timeout_on_primary" and model_name == "primary-slow":

                class HangingStream(httpx.AsyncByteStream):
                    async def __aiter__(self) -> AsyncIterator[bytes]:
                        await asyncio.sleep(0.25)
                        yield b"data: [DONE]\n\n"

                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    stream=HangingStream(),
                )

            if self.mode == "mid_stream_crash" and model_name == "primary-slow":

                class MidCrashStream(httpx.AsyncByteStream):
                    async def __aiter__(self) -> AsyncIterator[bytes]:
                        yield ('data: {"choices":[{"delta":{"content":"半截回答"}}]}\n\n'.encode())
                        await asyncio.sleep(0.25)

                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    stream=MidCrashStream(),
                )

            ok_sse = (
                'data: {"choices":[{"delta":{"content":"备用模型接管成功"},'
                '"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            ).encode()
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=ok_sse,
            )

    tx = StreamScenarioTransport(mode="ttft_timeout_on_primary")
    gateway = ModelGateway(
        store=store,
        cipher=cipher,
        host_resolver=_public_resolver,
        transport_override=tx,
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=cipher)

    prov = await svc.create_provider(
        ProviderCreateIn(preset_key="qwen", name="百炼", initial_api_key="sk-qwen-123456")
    )
    primary = await svc.create_model(
        ModelCreateIn(
            provider_id=prov.id,
            category=ModelCategory.LLM,
            model_name="primary-slow",
            display_name="主模型",
            ttft_timeout_seconds=1.0,
            capabilities=[ModelCapability.TEXT, ModelCapability.STREAMING],
        )
    )
    # 缩短快照超时时间以加速单测执行（0.05s）
    store.models[primary.id] = dataclasses.replace(
        store.models[primary.id],
        ttft_timeout_seconds=0.05,
    )
    backup = await svc.create_model(
        ModelCreateIn(
            provider_id=prov.id,
            category=ModelCategory.LLM,
            model_name="backup-fast",
            display_name="备用模型",
            capabilities=[ModelCapability.TEXT, ModelCapability.STREAMING],
        )
    )

    # 场景 1：首包前 TTFT 超时 -> 自动无缝降级到 backup-fast
    events = [
        ev
        async for ev in svc.chat_stream(
            ChatRequest(
                model_or_route=primary.id,
                fallback_models=(backup.id,),
                messages=(CanonicalMessage.user("测试首字超时"),),
            )
        )
    ]
    assert events[0].kind == "stream.start"
    assert events[0].route_trace is not None
    assert events[0].route_trace.resolved_model_id == backup.id
    assert events[0].route_trace.transition == "degraded"
    assert "".join(e.text_delta for e in events if e.kind == "text.delta") == "备用模型接管成功"

    # 场景 2：主模型已吐出 "半截回答"，随后流式空闲超时（把 idle 超时通过猴子补丁或异常触发）
    # 这里直接令 MidCrashStream 抛出 httpx.ReadError 验证已吐包后严禁静默切备用模型！
    class MidReadErrorTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            _ = request

            class BrokenStream(httpx.AsyncByteStream):
                async def __aiter__(self) -> AsyncIterator[bytes]:
                    yield ('data: {"choices":[{"delta":{"content":"已输出前半句"}}]}\n\n'.encode())
                    raise httpx.ReadError("upstream connection reset mid-stream")

            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=BrokenStream(),
            )

    gateway_mid = ModelGateway(
        store=store,
        cipher=cipher,
        host_resolver=_public_resolver,
        transport_override=MidReadErrorTransport(),
    )
    collected: list[str] = []
    with pytest.raises(ModelGatewayError):
        async for ev in gateway_mid.chat_stream(
            ChatRequest(
                model_or_route=primary.id,
                fallback_models=(backup.id,),
                messages=(CanonicalMessage.user("中途断流"),),
            )
        ):
            if ev.kind == "text.delta":
                collected.append(ev.text_delta)
    assert collected == ["已输出前半句"]


@pytest.mark.unit
@pytest.mark.security
async def test_bidirectional_tiering_image_inlining_json_fallback_and_sovereignty() -> None:
    """校验视觉升级+内网图片转运、长窗口升级、经济档降级、JSON 降级清洗与数据驻留主权守卫。"""
    store = InMemoryModelHubStore()
    cipher = _new_cipher()
    storage = FakeStorageFetcher({"parsed/doc_9/images/0.png": b"\x89PNG\r\n\x1a\nfakepng"})
    captured_models: list[tuple[str, dict[str, Any]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = loads(request.content)
        mname = body["model"]
        captured_models.append((mname, body))
        if mname == "self-hosted-no-json-schema":
            content = '好的，结果如下：\n```json\n{"answer": 42}\n```'
        else:
            content = f"handled_by:{mname}"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 6},
            },
        )

    gateway = ModelGateway(
        store=store,
        cipher=cipher,
        storage_fetcher=storage,
        host_resolver=_public_resolver,
        transport_override=httpx.MockTransport(_handler),
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=cipher)

    dom_prov = await svc.create_provider(
        ProviderCreateIn(preset_key="qwen", name="百炼境内", initial_api_key="sk-dom-123456")
    )
    overseas_prov = await svc.create_provider(
        ProviderCreateIn(preset_key="openai", name="OpenAI境外", initial_api_key="sk-oai-123456")
    )
    internal_prov = await svc.create_provider(
        ProviderCreateIn(
            preset_key="vllm",
            name="内网vLLM集群",
            base_url="http://10.0.10.5:8000/v1",
            initial_api_key="sk-internal",
        )
    )

    vl_model = await svc.create_model(
        ModelCreateIn(
            provider_id=dom_prov.id,
            category=ModelCategory.LLM,
            model_name="qwen-vl-max",
            display_name="千问视觉",
            tier=ModelTier.FLAGSHIP,
            capabilities=[ModelCapability.TEXT, ModelCapability.VISION],
        )
    )
    long_model = await svc.create_model(
        ModelCreateIn(
            provider_id=dom_prov.id,
            category=ModelCategory.LLM,
            model_name="qwen-long-1m",
            display_name="千问长窗口",
            max_context_tokens=1_000_000,
            capabilities=[ModelCapability.TEXT],
        )
    )
    eco_model = await svc.create_model(
        ModelCreateIn(
            provider_id=dom_prov.id,
            category=ModelCategory.LLM,
            model_name="qwen-flash",
            display_name="千问经济档",
            tier=ModelTier.ECONOMY,
            capabilities=[ModelCapability.TEXT],
        )
    )
    primary_model = await svc.create_model(
        ModelCreateIn(
            provider_id=dom_prov.id,
            category=ModelCategory.LLM,
            model_name="qwen-plus",
            display_name="千问主力",
            max_context_tokens=1000,
            capabilities=[ModelCapability.TEXT],
            vision_upgrade_model_id=vl_model.id,
            long_context_upgrade_model_id=long_model.id,
        )
    )
    overseas_model = await svc.create_model(
        ModelCreateIn(
            provider_id=overseas_prov.id,
            category=ModelCategory.LLM,
            model_name="gpt-4.1",
            display_name="GPT-4.1",
            capabilities=[ModelCapability.TEXT],
        )
    )
    internal_model = await svc.create_model(
        ModelCreateIn(
            provider_id=internal_prov.id,
            category=ModelCategory.LLM,
            model_name="self-hosted-no-json-schema",
            display_name="内网模型",
            capabilities=[ModelCapability.TEXT],
        )
    )

    await svc.create_route(
        ModelRouteCreateIn(
            alias="@default/chat",
            category=ModelCategory.LLM,
            primary_model_id=primary_model.id,
            economy_model_id=eco_model.id,
            fallback_model_ids=[overseas_model.id],
            max_data_residency=DataResidency.OVERSEAS,
        )
    )

    # 1. 内网图片自动转 Base64 + 纯文本主模型主动升级至 qwen-vl-max
    r_vis = await svc.chat(
        ChatRequest(
            model_or_route="@default/chat",
            messages=(
                CanonicalMessage(
                    role="user",
                    parts=(
                        ImagePart(storage_key="parsed/doc_9/images/0.png", mime_type="image/png"),
                    ),
                ),
            ),
        )
    )
    assert r_vis.route_trace.resolved_model_name == "qwen-vl-max"
    assert r_vis.route_trace.transition == "upgraded"
    assert r_vis.route_trace.reason == "vision_capability_upgrade"
    sent_img_url = captured_models[-1][1]["messages"][0]["content"][0]["image_url"]["url"]
    assert sent_img_url.startswith("data:image/png;base64,")

    # 2. 输入超 85% 水位（1000 * 0.85 = 850 tokens）主动升级至 qwen-long-1m
    long_prompt = "企业规章制度条款内容" * 200
    r_long = await svc.chat(
        ChatRequest(
            model_or_route="@default/chat",
            messages=(CanonicalMessage.user(long_prompt),),
        )
    )
    assert r_long.route_trace.resolved_model_name == "qwen-long-1m"
    assert r_long.route_trace.transition == "upgraded"
    assert r_long.route_trace.reason == "context_window_upgrade"

    # 3. 轻量任务 / 预算软超限主动降级至 qwen-flash
    r_eco = await svc.chat(
        ChatRequest(
            model_or_route="@default/chat",
            messages=(CanonicalMessage.user("提取标题"),),
            attribution=AttributionContext(prefer_tier=ModelTier.ECONOMY),
        )
    )
    assert r_eco.route_trace.resolved_model_name == "qwen-flash"
    assert r_eco.route_trace.transition == "degraded"
    assert r_eco.route_trace.reason == "economy_tier_routing"

    # 4. 结构化输出 json_schema 在不支持该能力的自建模型上优雅降级并清洗 ```json 围栏
    r_json = await svc.chat(
        ChatRequest(
            model_or_route=internal_model.id,
            messages=(CanonicalMessage.user("给出答案"),),
            response_format=ResponseFormatConfig(
                kind="json_schema",
                schema_name="answer_box",
                json_schema={"type": "object", "properties": {"answer": {"type": "integer"}}},
            ),
        )
    )
    assert loads(r_json.text) == {"answer": 42}

    # 5. 数据驻留主权守卫：要求 INTERNAL（数据不出内网）却请求境内公有云 @default/chat -> 403 拒绝！
    with pytest.raises(SovereigntyViolationError):
        await svc.chat(
            ChatRequest(
                model_or_route="@default/chat",
                messages=(CanonicalMessage.user("机密合同"),),
                attribution=AttributionContext(max_data_residency=DataResidency.INTERNAL),
            )
        )


@pytest.mark.unit
@pytest.mark.security
async def test_self_hosted_ssrf_guard_affinity_and_concurrency_overflow() -> None:
    """校验自建集群云元数据 SSRF 封禁、前缀缓存一致性哈希亲和与 GPU 并发槽位满载溢出。"""
    store = InMemoryModelHubStore()
    cipher = _new_cipher()
    self_hosted = SelfHostedClusterManager(slot_wait_timeout_seconds=0.05)

    active_on_nodes: dict[str, int] = {}

    class SlowSelfHostedTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            host = request.url.host
            active_on_nodes[host] = active_on_nodes.get(host, 0) + 1
            await asyncio.sleep(0.15)
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": f"node:{host}"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 3},
                },
            )

    gateway = ModelGateway(
        store=store,
        cipher=cipher,
        self_hosted=self_hosted,
        transport_override=SlowSelfHostedTransport(),
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=cipher)

    # 1. 安全底线：自建入口严禁指向 169.254.169.254 云元数据，公有云入口严禁指向 127.0.0.1
    with pytest.raises(SSRFBlockedError):
        await svc.create_provider(
            ProviderCreateIn(
                preset_key="vllm",
                name="恶意元数据探测",
                base_url="http://169.254.169.254/latest/meta-data",
            )
        )
    with pytest.raises(SSRFBlockedError):
        await svc.create_provider(
            ProviderCreateIn(
                preset_key="openai",
                name="伪装公有云跳板",
                base_url="http://127.0.0.1:8000/v1",
            )
        )

    # 2. 合法登记两台内网 vLLM GPU 节点（每台 max_concurrency=1）
    vllm = await svc.create_provider(
        ProviderCreateIn(
            preset_key="vllm",
            name="内网vLLM双卡集群",
            base_url="http://10.20.0.1:8000/v1",
        )
    )
    from app.model_hub.schemas import EndpointCreateIn

    await svc.add_endpoint(
        vllm.id,
        EndpointCreateIn(name="gpu-node-1", base_url="http://10.20.0.1:8000/v1", max_concurrency=1),
    )
    await svc.add_endpoint(
        vllm.id,
        EndpointCreateIn(name="gpu-node-2", base_url="http://10.20.0.2:8000/v1", max_concurrency=1),
    )
    mdl = await svc.create_model(
        ModelCreateIn(
            provider_id=vllm.id,
            category=ModelCategory.LLM,
            model_name="Qwen2.5-72B-Instruct",
            display_name="内网千问72B",
            capabilities=[ModelCapability.TEXT],
        )
    )

    # 并发发起 2 个同会话请求：第 1 个占满首选亲和节点，第 2 个等待 0.05s 后自动溢出到第 2 台节点！
    req = ChatRequest(
        model_or_route=mdl.id,
        messages=(CanonicalMessage.user("并发压测"),),
        attribution=AttributionContext(agent_id="agt_1", conversation_id="conv_same"),
    )
    res1, res2 = await asyncio.gather(svc.chat(req), svc.chat(req))
    used_urls = {res1.route_trace.endpoint_url, res2.route_trace.endpoint_url}
    assert used_urls == {"http://10.20.0.1:8000/v1", "http://10.20.0.2:8000/v1"}
    transitions = {res1.route_trace.transition, res2.route_trace.transition}
    assert transitions == {"direct", "endpoint_failover"}


@pytest.mark.unit
async def test_embedding_cache_dim_guard_and_admin_rest_endpoints(
    test_settings: Settings,
) -> None:
    """校验向量 Query 缓存命中、维度篡改阻断以及 /api/admin/v1/model-hub 全套管理与连通探针接口。"""
    store = InMemoryModelHubStore()
    cipher = _new_cipher()
    cache = CacheClient(FakeAsyncCacheRedis())
    upstream_embed_calls = 0
    return_wrong_dims = False

    def _admin_handler(request: httpx.Request) -> httpx.Response:
        nonlocal upstream_embed_calls
        url = str(request.url)
        if url.endswith("/embeddings"):
            upstream_embed_calls += 1
            body = loads(request.content)
            vec = [0.5] * 16 if return_wrong_dims else [0.125] * 32
            return httpx.Response(
                200,
                json={
                    "data": [{"index": i, "embedding": vec} for i, _ in enumerate(body["input"])],
                    "usage": {"prompt_tokens": 4, "total_tokens": 4},
                },
            )
        if url.endswith("/reranks"):
            return httpx.Response(
                200,
                json={"results": [{"index": 0, "relevance_score": 0.99}]},
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            },
        )

    gateway = ModelGateway(
        store=store,
        cipher=cipher,
        cache=cache,
        host_resolver=_public_resolver,
        transport_override=httpx.MockTransport(_admin_handler),
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=cipher)

    app = create_app(validate_settings_on_startup=False)
    app.dependency_overrides[get_model_hub_service] = lambda: svc
    # 后台接口走会话权限：登录一个有「查看模型」「管理模型」的运维账号
    iam = attach_iam_test_state(app, settings=test_settings)
    ops = await iam.login_as("ops_tester", permissions={"model.read", "model.manage"})

    secret_plain = "-".join(("sk", "super-secret-bailian-key-998877"))
    async with ops.client as client:
        # 1. 查询内置 11 大预设（6 大云厂商 + 4 类自建 + 通用入口）
        presets_resp = await client.get("/api/admin/v1/model-hub/presets")
        assert presets_resp.status_code == 200
        preset_keys = {p["key"] for p in presets_resp.json()}
        assert {"qwen", "deepseek", "glm", "openai", "claude", "gemini", "vllm"} <= preset_keys

        # 2. 创建供应商并校验 API 响应绝不泄露明文或密文密钥
        create_prov = await client.post(
            "/api/admin/v1/model-hub/providers",
            json={
                "preset_key": "qwen",
                "name": "阿里云百炼主账号",
                "initial_api_key": secret_plain,
            },
        )
        assert create_prov.status_code == 201
        raw_json_text = create_prov.text
        assert secret_plain not in raw_json_text
        assert "enc:v1" not in raw_json_text
        prov_id = create_prov.json()["id"]
        assert create_prov.json()["credentials"][0]["secret_prefix"] == "sk-su...877"

        # 3. 注册 LLM / Embedding / Rerank 三类模型并逐一执行 POST /models/{id}/test 连通性验收
        llm_resp = await client.post(
            "/api/admin/v1/model-hub/models",
            json={
                "provider_id": prov_id,
                "category": "llm",
                "model_name": "qwen-plus",
                "display_name": "千问 Plus",
                "capabilities": ["text", "streaming"],
            },
        )
        emb_resp = await client.post(
            "/api/admin/v1/model-hub/models",
            json={
                "provider_id": prov_id,
                "category": "embedding",
                "model_name": "text-embedding-v4",
                "display_name": "百炼向量 v4",
                "default_params": {"dims": 32},
            },
        )
        rerank_resp = await client.post(
            "/api/admin/v1/model-hub/models",
            json={
                "provider_id": prov_id,
                "category": "rerank",
                "model_name": "qwen3-rerank",
                "display_name": "百炼重排",
            },
        )
        llm_id = llm_resp.json()["id"]
        emb_id = emb_resp.json()["id"]
        rerank_id = rerank_resp.json()["id"]

        for mid in (llm_id, emb_id, rerank_id):
            probe = await client.post(f"/api/admin/v1/model-hub/models/{mid}/test")
            assert probe.status_code == 200
            assert probe.json()["ok"] is True

        # 4. 创建不可变向量空间（锁定 dims=32）
        space_resp = await client.post(
            "/api/admin/v1/model-hub/embedding-spaces",
            json={"name": "kb-default-32d", "model_id": emb_id, "dims": 32},
        )
        assert space_resp.status_code == 201
        space_id = space_resp.json()["id"]

    # 5. 验证 Query 向量缓存：第 2 次查询完全命中缓存，不再请求上游
    upstream_embed_calls = 0
    e1 = await svc.embed(
        EmbedRequest(space_id=space_id, texts=("什么是年假",), input_kind=EmbedInputKind.QUERY)
    )
    e2 = await svc.embed(
        EmbedRequest(space_id=space_id, texts=("什么是年假",), input_kind=EmbedInputKind.QUERY)
    )
    assert e1.cache_hits == 0
    assert e2.cache_hits == 1
    assert upstream_embed_calls == 1

    # 6. 验证维度不符 Fail-Closed 阻断
    return_wrong_dims = True
    with pytest.raises(EmbeddingDimensionMismatchError):
        await svc.embed(
            EmbedRequest(
                space_id=space_id,
                texts=("新文档切片",),
                input_kind=EmbedInputKind.DOCUMENT,
            )
        )


@pytest.mark.unit
async def test_distributed_key_cooldown_self_hosted_slots_and_oauth_cache() -> None:
    """验证 P1-5：跨实例共享 Redis Key 冷却、分布式租约式并发槽位与 OAuth2 令牌缓存。"""
    from app.model_hub.adapters.auth import OAuth2TokenCache
    from app.model_hub.domain import AuthType, DialectKind, HostingType, ProtocolKind
    from tests.conftest import FakeAsyncRedis

    shared_redis = FakeAsyncRedis()

    # 1. 多实例 Key 池：实例 A 将 cred_1 标记为 401 无效后，写入本地隔离集与 Redis
    pool_a = CredentialPoolManager(redis_client=shared_redis)
    pool_b = CredentialPoolManager(redis_client=shared_redis)
    c1 = CredentialSnapshot(
        id="cred_1",
        provider_id="prv_1",
        label="k1",
        secret_enc="enc1",
        secret_prefix="sk-1",
        priority=0,
    )
    c2 = CredentialSnapshot(
        id="cred_2",
        provider_id="prv_1",
        label="k2",
        secret_enc="enc2",
        secret_prefix="sk-2",
        priority=1,
    )
    prov = ProviderSnapshot(
        id="prv_1",
        preset_key="qwen",
        name="多实例测试",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=None,
        rerank_protocol=None,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.BEARER,
        base_url="https://api.example.com/v1",
        credentials=(c1, c2),
    )

    from app.model_hub.domain import ModelCredentialError

    await pool_a.mark_failure_async("cred_1", ModelCredentialError("401 invalid"))
    assert "cred_1" in pool_a._credential_local.invalid_until

    ordered_b = await pool_b.select_ordered_credentials_async(prov)
    assert [c.id for c in ordered_b if c is not None] == ["cred_2"]

    # 2. 多实例自建分布式并发槽位（max_concurrency=1）：实例 A 持槽时实例 B 等待超时触发溢出
    mgr_a = SelfHostedClusterManager(slot_wait_timeout_seconds=0.04, redis_client=shared_redis)
    mgr_b = SelfHostedClusterManager(slot_wait_timeout_seconds=0.04, redis_client=shared_redis)
    ep = EndpointSnapshot(
        id="ep_dist_1",
        provider_id="prv_sh",
        name="gpu-1",
        base_url="http://10.20.0.10:8000/v1",
        max_concurrency=1,
    )

    from app.model_hub.domain import ModelUpstreamUnavailableError

    async with mgr_a.acquire_slot(ep, is_self_hosted=True):
        with pytest.raises(ModelUpstreamUnavailableError) as full_exc:
            async with mgr_b.acquire_slot(ep, is_self_hosted=True):
                pass
        assert full_exc.value.code == "SELF_HOSTED_CONCURRENCY_FULL"

    # 实例 A 释放后实例 B 可以立即获取到槽位
    async with mgr_b.acquire_slot(ep, is_self_hosted=True):
        pass

    # 3. 跨实例加密 OAuth2 令牌缓存：实例 A 换取一次后，实例 B 命中 Redis 缓存不再请求 IDP
    cipher = _new_cipher()
    idp_calls = 0

    def _idp_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal idp_calls
        idp_calls += 1
        return httpx.Response(200, json={"access_token": "dist-jwt-999", "expires_in": 600})

    l2_cache = CacheClient(shared_redis, namespace="oauth")
    oauth_a = OAuth2TokenCache(cache=l2_cache, cipher=cipher)
    oauth_b = OAuth2TokenCache(cache=l2_cache, cipher=cipher)
    secret_json = (
        '{"token_url":"https://idp.example.com/token","client_id":"c1","client_secret":"s1"}'
    )

    tok_a = await oauth_a.get_bearer_token(
        secret_json,
        resolver=_public_resolver,
        transport=httpx.MockTransport(_idp_handler),
    )
    tok_b = await oauth_b.get_bearer_token(
        secret_json,
        resolver=_public_resolver,
        transport=httpx.MockTransport(_idp_handler),
    )
    assert tok_a == "dist-jwt-999"
    assert tok_b == "dist-jwt-999"
    assert idp_calls == 1


@pytest.mark.unit
async def test_autonomous_usage_and_cooldown_tx_survives_main_rollback() -> None:
    """验证 P0-3：即使外层请求事务因后续异常整体回滚，计量用量与 Key 冷却独立短事务仍提交成功。"""
    from unittest.mock import AsyncMock, MagicMock

    from app.model_hub.domain import ModelCredentialError
    from app.model_hub.repo import SqlAlchemyModelHubRepository

    main_session = AsyncMock()
    main_session.add = MagicMock()
    tx_session = AsyncMock()
    tx_session.add = MagicMock()

    class _TxCtx:
        async def __aenter__(self) -> AsyncMock:
            return tx_session

        async def __aexit__(self, *args: object) -> None:
            return None

    repo = SqlAlchemyModelHubRepository(
        main_session,
        session_factory=lambda: _TxCtx(),  # type: ignore[arg-type,return-value]
    )

    await repo.record_usage(
        UsageLogRecord(
            provider_id="prv_1",
            model_id="mdl_1",
            credential_id="cred_1",
            category="llm",
            input_tokens=10,
            output_tokens=20,
            cost_cny=0.05,
        )
    )
    await repo.mark_credential_cooldown(
        "cred_1",
        status=CredentialStatus.INVALID,
        cooldown_until=None,
        error_message=str(ModelCredentialError("401")),
    )

    # 独立短事务必须写入 tx_session 并提交两次，与外层 main_session 完全隔离
    assert tx_session.add.call_count == 1
    assert tx_session.execute.call_count == 1
    assert tx_session.commit.call_count == 2
    assert main_session.add.call_count == 0
    assert main_session.execute.call_count == 0


@pytest.mark.unit
async def test_non_idempotent_media_job_submit_does_not_retry_on_timeout() -> None:
    """验证 P1-7：非幂等 submit_media_job 遇超时禁止切模型重复提交，建连失败可切换。"""
    from app.model_hub.domain import MediaJobSubmitRequest, ModelUpstreamUnavailableError

    store = InMemoryModelHubStore()
    cipher = _new_cipher()
    calls: list[str] = []
    mode = "timeout"

    def _media_handler(request: httpx.Request) -> httpx.Response:
        body = loads(request.content)
        model_name = str(body.get("model", ""))
        calls.append(model_name)
        if model_name == "primary-img":
            if mode == "timeout":
                raise httpx.ReadTimeout("upstream slow", request=request)
            if mode == "connect_fail":
                raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(
            200,
            json={"output": {"task_id": "job_fb_01", "task_status": "PENDING"}},
        )

    gateway = ModelGateway(
        store=store,
        cipher=cipher,
        host_resolver=_public_resolver,
        transport_override=httpx.MockTransport(_media_handler),
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=cipher)

    prov = await svc.create_provider(
        ProviderCreateIn(preset_key="qwen", name="百炼生图", initial_api_key="sk-img-1")
    )
    from app.model_hub.domain import ProtocolKind

    m_primary = await svc.create_model(
        ModelCreateIn(
            provider_id=prov.id,
            category=ModelCategory.IMAGE_GEN,
            model_name="primary-img",
            display_name="主生图模型",
            protocol_override=ProtocolKind.DASHSCOPE_ASYNC,
        )
    )
    m_fallback = await svc.create_model(
        ModelCreateIn(
            provider_id=prov.id,
            category=ModelCategory.IMAGE_GEN,
            model_name="fallback-img",
            display_name="备生图模型",
            protocol_override=ProtocolKind.DASHSCOPE_ASYNC,
        )
    )

    # 1. ReadTimeout -> 请求可能已到达上游受理，严禁切换备用模型重复扣费提交
    mode = "timeout"
    with pytest.raises(ModelUpstreamUnavailableError) as timeout_exc:
        await svc.submit_media_job(
            MediaJobSubmitRequest(
                model_or_route=m_primary.id,
                fallback_models=(m_fallback.id,),
                prompt="测试超时不重复生图",
            )
        )
    assert timeout_exc.value.code == "UPSTREAM_TIMEOUT"
    assert calls == ["primary-img"]

    # 2. ConnectError -> 请求明确未到达上游，安全切换备用模型
    calls.clear()
    mode = "connect_fail"
    res = await svc.submit_media_job(
        MediaJobSubmitRequest(
            model_or_route=m_primary.id,
            fallback_models=(m_fallback.id,),
            prompt="测试建连失败允许降级",
        )
    )
    assert res.model_name == "fallback-img"
    assert calls == ["primary-img", "fallback-img"]


@pytest.mark.unit
async def test_catalog_cache_batch_planner_and_http_client_pool_reuse() -> None:
    """验证 P1-3（目录缓存命中、写失效及路由计划无 N+1 单次加载）与 P1-4（HTTP 连接池复用）。"""
    from unittest.mock import AsyncMock

    from app.core.http_client import HttpClientPool, MTLSConfig
    from app.model_hub.adapters.base import UpstreamConnection
    from app.model_hub.domain import AuthType, DialectKind, HostingType, ProtocolKind
    from app.model_hub.repo import CachedModelHubStore, CatalogSnapshotCache
    from app.model_hub.routing import ModelRoutingPlanner

    # 1. 验证 CatalogSnapshotCache 缓存命中、写后失效及 Redis Pub/Sub 通知
    base = InMemoryModelHubStore()
    fake_pub = AsyncMock()
    shared_cache = CatalogSnapshotCache(ttl_seconds=10.0, redis_client=fake_pub)
    cached_store = CachedModelHubStore(base, shared_cache)

    cipher = _new_cipher()
    gw = ModelGateway(store=cached_store, cipher=cipher)
    svc = ModelHubService(store=cached_store, gateway=gw, cipher=cipher)

    p = await svc.create_provider(ProviderCreateIn(preset_key="qwen", name="百炼"))
    m = await svc.create_model(
        ModelCreateIn(
            provider_id=p.id,
            category=ModelCategory.LLM,
            model_name="qwen-plus",
            display_name="千问 Plus",
            capabilities=[ModelCapability.TEXT],
        )
    )
    assert fake_pub.publish.called
    shared_cache.clear_local("all")

    # 第一次读取回源，第二次命中内存缓存（即使篡改底层 base 仍读缓存；清本地或写操作后读新值）
    call_counter = {"get_model": 0, "get_provider": 0, "batch_models": 0, "batch_providers": 0}
    orig_get_model = base.get_model
    orig_get_provider = base.get_provider
    orig_get_models_by_ids = base.get_models_by_ids
    orig_get_providers_by_ids = base.get_providers_by_ids

    async def _counted_model(mid: str) -> ModelSnapshot | None:
        call_counter["get_model"] += 1
        return await orig_get_model(mid)

    async def _counted_provider(pid: str) -> ProviderSnapshot | None:
        call_counter["get_provider"] += 1
        return await orig_get_provider(pid)

    async def _counted_batch_models(mids: Sequence[str]) -> dict[str, ModelSnapshot]:
        call_counter["batch_models"] += 1
        return await orig_get_models_by_ids(mids)

    async def _counted_batch_providers(pids: Sequence[str]) -> dict[str, ProviderSnapshot]:
        call_counter["batch_providers"] += 1
        return await orig_get_providers_by_ids(pids)

    base.get_model = _counted_model  # type: ignore[method-assign]
    base.get_provider = _counted_provider  # type: ignore[method-assign]
    base.get_models_by_ids = _counted_batch_models  # type: ignore[method-assign]
    base.get_providers_by_ids = _counted_batch_providers  # type: ignore[method-assign]

    planner = ModelRoutingPlanner(cached_store)
    await planner.build_chat_plan(
        target=m.id,
        estimated_input_tokens=10,
        required_capabilities={ModelCapability.TEXT},
        explicit_fallbacks=(),
        max_data_residency=DataResidency.DOMESTIC,
    )
    first_counts = dict(call_counter)
    assert first_counts["get_model"] == 1
    assert first_counts["get_provider"] == 1

    # 第二次构建计划：完全命中 CatalogSnapshotCache，底层数据库调用增量全部为 0
    await planner.build_chat_plan(
        target=m.id,
        estimated_input_tokens=10,
        required_capabilities={ModelCapability.TEXT},
        explicit_fallbacks=(),
        max_data_residency=DataResidency.DOMESTIC,
    )
    assert call_counter == first_counts

    # 2. 验证 HttpClientPool 按 (proxy_url, mtls, allow_private) 维度复用并安全关闭
    pool = HttpClientPool()
    c_a1 = pool.get_client(proxy_url=None, allow_private=False)
    c_a2 = pool.get_client(proxy_url=None, allow_private=False)
    c_b = pool.get_client(proxy_url="http://10.0.0.2:3128", allow_private=False)
    c_c = pool.get_client(proxy_url=None, allow_private=True)
    assert c_a1 is c_a2
    assert c_a1 is not c_b
    assert c_a1 is not c_c

    conn1 = UpstreamConnection(
        provider_id="p1",
        model_name="m1",
        protocol=ProtocolKind.OPENAI_COMPAT,
        dialect=DialectKind.STANDARD,
        base_url="https://api.example.com/v1",
        auth_type=AuthType.BEARER,
        api_key="k1",
        http_client_pool=pool,
    )
    conn2 = UpstreamConnection(
        provider_id="p2",
        model_name="m2",
        protocol=ProtocolKind.OPENAI_COMPAT,
        dialect=DialectKind.STANDARD,
        base_url="https://other.example.com/v1",
        auth_type=AuthType.BEARER,
        api_key="k2",
        http_client_pool=pool,
    )
    async with conn1.create_http_client() as hc1, conn2.create_http_client() as hc2:
        assert hc1._client is hc2._client
        assert hc1._default_headers != hc2._default_headers
    # 退出上下文不会关闭共享连接池，直到显式调用 pool.aclose()
    assert not c_a1.is_closed
    await pool.aclose()
    assert c_a1.is_closed
    _ = (HostingType, MTLSConfig)
