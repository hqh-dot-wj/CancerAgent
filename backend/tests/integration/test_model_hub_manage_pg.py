"""真实 PostgreSQL：管理接口（docs/design/model-hub-v2.md 第 6 节，验收第 7–11 条）。

每个 `async with _request(...)` 是一次请求：一个会话，结束时提交（同 provide_model_hub_service）。
目录快照缓存与 Key 池跨请求共享，验证「改完立刻调用，看到的是新配置」。知识库的引用源用替身登记。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from ipaddress import ip_network
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.crypto import EnvelopeCipher
from app.core.errors import AppError
from app.model_hub.admin.management import Actor, ManagementDeps, ModelHubManagement
from app.model_hub.admin.references import ModelReferenceRegistry
from app.model_hub.admin_service import ModelHubAdminService
from app.model_hub.domain import (
    AuthType,
    CanonicalMessage,
    ChatRequest,
    CredentialStatus,
    DataResidency,
    DialectKind,
    HostingType,
    ModelCategory,
    ModelCredentialError,
    ProtocolKind,
    ResourceStatus,
)
from app.model_hub.domain.references import ExternalReference, ReferenceKind, ReferenceQuery
from app.model_hub.domain.snapshots import EndpointSnapshot, ProviderSnapshot
from app.model_hub.gateway import ModelGateway
from app.model_hub.manage_repo import SqlAlchemyManageStore
from app.model_hub.repo import (
    CachedModelHubStore,
    CatalogSnapshotCache,
    SqlAlchemyModelHubRepository,
)
from app.model_hub.routing import CredentialPoolManager
from app.model_hub.schemas import (
    CredentialCreateIn,
    EmbeddingSpaceCreateIn,
    ModelCreateIn,
    ModelOut,
    ModelRouteCreateIn,
    PricingConfigIn,
    ProviderCreateIn,
    ProviderOut,
)
from app.model_hub.schemas.manage import (
    CredentialRotateIn,
    CredentialUpdateIn,
    ModelUpdateIn,
    ProviderUpdateIn,
    RouteUpdateIn,
)
from app.model_hub.tables import (
    ModelTable,
    ModelUsageLogTable,
    ProviderCredentialTable,
    ProviderEndpointTable,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

CIPHER = EnvelopeCipher(active_version=1, key_ring={1: "it-model-hub-manage-secret-32b!"})
PRIVATE = [ip_network("10.0.0.0/8")]
ACTOR = Actor(actor_id="usr_ops", client_ip="10.9.9.9")
NATIVE_DIMS = 48
BIG_MODEL = "text-embedding-big"
BIG_DIMS = 2048
SELF_BASE = "http://10.0.0.5:8000/v1"
NODE_A, NODE_B = "10.0.0.6", "10.0.0.7"
CONNECTIVITY = "connectivity_test"


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


@dataclass
class Upstream:
    """按路径应答的假上游：failing 里的主机一律 503，带 sk-bad 的 Key 一律 401。"""

    requests: list[httpx.Request] = field(default_factory=list)
    failing: set[str] = field(default_factory=set)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host in self.failing:
            return httpx.Response(HTTPStatus.SERVICE_UNAVAILABLE, json={"error": "down"})
        if "sk-bad" in request.headers.get("authorization", ""):
            return httpx.Response(HTTPStatus.UNAUTHORIZED, json={"error": {"message": "bad key"}})
        path = request.url.path
        if path.endswith("/models"):
            return httpx.Response(HTTPStatus.OK, json={"object": "list", "data": []})
        body = json.loads(request.content)
        if path.endswith("/embeddings"):
            native = BIG_DIMS if body["model"] == BIG_MODEL else NATIVE_DIMS
            vec = [0.5] * body.get("dimensions", native)
            data = [{"index": i, "embedding": vec} for i, _ in enumerate(body["input"])]
            return httpx.Response(HTTPStatus.OK, json={"data": data, "usage": {"prompt_tokens": 1}})
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    def chat_calls(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith("/chat/completions")]


@dataclass
class FakeKnowledgeRefs:
    """知识库引用源的替身：refs 按被引用对象（模型 id、别名、空间 id 的字符串）登记。"""

    refs: dict[str, list[ExternalReference]] = field(default_factory=dict)

    async def find_references(
        self, session: AsyncSession, query: ReferenceQuery
    ) -> list[ExternalReference]:
        _ = session
        keys = [*query.model_ids, *query.route_aliases, *(str(s) for s in query.space_ids)]
        return [ref for key in keys for ref in self.refs.get(key, [])]

    async def describe(
        self, session: AsyncSession, kind: str, ids: Sequence[str]
    ) -> dict[str, str]:
        _ = (session, kind, ids)
        return {}


@dataclass
class Shared:
    """跨请求共享：目录快照缓存、Key 池、假上游、引用注册表。"""

    factory: Factory
    upstream: Upstream = field(default_factory=Upstream)
    cache: CatalogSnapshotCache = field(default_factory=CatalogSnapshotCache)
    key_pool: CredentialPoolManager = field(default_factory=CredentialPoolManager)
    knowledge: FakeKnowledgeRefs = field(default_factory=FakeKnowledgeRefs)

    def registry(self) -> ModelReferenceRegistry:
        registry = ModelReferenceRegistry()
        registry.register(self.knowledge)
        return registry


@dataclass
class Hub:
    repo: SqlAlchemyModelHubRepository
    store: CachedModelHubStore
    gateway: ModelGateway
    admin: ModelHubAdminService
    manage: ModelHubManagement


@asynccontextmanager
async def _request(shared: Shared) -> AsyncIterator[Hub]:
    transport = httpx.MockTransport(shared.upstream)
    async with shared.factory() as session:
        repo = SqlAlchemyModelHubRepository(session, session_factory=shared.factory)
        store = CachedModelHubStore(repo, shared.cache)
        gateway = ModelGateway(
            store=store,
            cipher=CIPHER,
            key_pool=shared.key_pool,
            host_resolver=_public_resolver,
            transport_override=transport,
            allowed_cidrs=PRIVATE,
        )
        admin = ModelHubAdminService(
            store=store,
            gateway=gateway,
            cipher=CIPHER,
            audit_session=session,
            allowed_cidrs=PRIVATE,
            host_resolver=_public_resolver,
            auth_probe_transport=transport,
        )
        deps = ManagementDeps(
            catalog=store,
            gateway=gateway,
            cipher=CIPHER,
            manage_store=SqlAlchemyManageStore(session, invalidator=shared.cache),
            audit_session=session,
            references=shared.registry(),
            key_pool=shared.key_pool,
            allowed_cidrs=PRIVATE,
            host_resolver=_public_resolver,
            probe_transport=transport,
        )
        try:
            yield Hub(repo, store, gateway, admin, ModelHubManagement(deps))
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@pytest.fixture
def shared(pg_engine: AsyncEngine) -> Shared:
    return Shared(async_sessionmaker(bind=pg_engine, expire_on_commit=False, autoflush=False))


async def _error(call: Any) -> AppError:
    with pytest.raises(AppError) as caught:
        await call
    return caught.value


async def _audits(shared: Shared) -> list[AuditLogTable]:
    async with shared.factory() as session:
        stmt = select(AuditLogTable).order_by(AuditLogTable.at)
        return list((await session.execute(stmt)).scalars().all())


async def _usage(shared: Shared) -> list[ModelUsageLogTable]:
    async with shared.factory() as session:
        stmt = select(ModelUsageLogTable).order_by(ModelUsageLogTable.id)
        return list((await session.execute(stmt)).scalars().all())


def _ping(target: str) -> ChatRequest:
    return ChatRequest(
        model_or_route=target, messages=(CanonicalMessage.user("ping"),), max_output_tokens=16
    )


async def _cloud(hub: Hub, name: str = "百炼", key: str = "sk-good-1") -> ProviderOut:
    return await hub.admin.create_provider(
        ProviderCreateIn(preset_key="qwen", name=name, initial_api_key=key)
    )


async def _llm(hub: Hub, provider_id: str, model_name: str, **extra: Any) -> ModelOut:
    return await hub.admin.create_model(
        ModelCreateIn(
            provider_id=provider_id,
            category=ModelCategory.LLM,
            model_name=model_name,
            display_name=model_name,
            **extra,
        )
    )


async def _embedding(hub: Hub, provider_id: str, model_name: str) -> ModelOut:
    return await hub.admin.create_model(
        ModelCreateIn(
            provider_id=provider_id,
            category=ModelCategory.EMBEDDING,
            model_name=model_name,
            display_name=model_name,
        )
    )


# --- 验收 7：修改、停用、启用生效，写审计，目录缓存失效 ---


async def test_updates_and_toggles_apply_immediately(shared: Shared) -> None:
    async with _request(shared) as hub:
        provider = await _cloud(hub)
        plus = await _llm(hub, provider.id, "qwen-plus")
        qmax = await _llm(hub, provider.id, "qwen-max")
        route = await hub.admin.create_route(
            ModelRouteCreateIn(
                alias="@chat",
                category=ModelCategory.LLM,
                primary_model_id=plus.id,
                description="对话",
            )
        )
    assert (plus.provider_name, route.description) == ("百炼", "对话")
    assert plus.updated_at is not None and route.updated_at is not None

    async with _request(shared) as hub:
        await hub.store.get_model(plus.id)  # 先把旧快照放进缓存
        payload = ModelUpdateIn(
            display_name="千问 Plus", pricing=PricingConfigIn(input_per_1m_cny=0.8)
        )
        updated = await hub.manage.update_model(plus.id, payload, actor=ACTOR)
        cached = await hub.store.get_model(plus.id)
    assert (updated.display_name, updated.pricing.input_per_1m_cny) == ("千问 Plus", 0.8)
    assert cached is not None and cached.display_name == "千问 Plus"
    assert updated.updated_at is not None and updated.updated_at > plus.updated_at

    async with _request(shared) as hub:
        disabled = await hub.manage.set_model_enabled(plus.id, enabled=False, actor=ACTOR)
        err = await _error(hub.gateway.chat(_ping(plus.id)))
    assert disabled.status == ResourceStatus.DISABLED
    assert err.code == "MODEL_NOT_FOUND_OR_DISABLED"

    async with _request(shared) as hub:
        err = await _error(
            hub.manage.update_route(route.id, RouteUpdateIn(economy_model_id=None), actor=ACTOR)
        )
        assert err.code == "ROUTE_TARGET_MODEL_DISABLED"
    async with _request(shared) as hub:
        await hub.manage.set_model_enabled(plus.id, enabled=True, actor=ACTOR)
        moved = await hub.manage.update_route(
            route.id, RouteUpdateIn(primary_model_id=qmax.id, description=None), actor=ACTOR
        )
        await hub.gateway.chat(_ping("@chat"))
        tested = await hub.manage.test_route(route.id, actor=ACTOR)
    assert (moved.primary_model_id, moved.description) == (qmax.id, None)
    assert json.loads(shared.upstream.chat_calls()[-1].content)["model"] == "qwen-max"
    assert (tested.ok, tested.served_model_id, tested.transition) == (True, qmax.id, "direct")

    async with _request(shared) as hub:
        headers = {"X-Tenant": "tenant-secret-value"}
        renamed = await hub.manage.update_provider(
            provider.id, ProviderUpdateIn(name="百炼主账号", custom_headers=headers), actor=ACTOR
        )
        await hub.gateway.chat(_ping(qmax.id))
        listed = await hub.admin.list_models()
    assert renamed.custom_header_names == ["X-Tenant"]
    assert "tenant-secret-value" not in renamed.model_dump_json()
    assert shared.upstream.chat_calls()[-1].headers["x-tenant"] == "tenant-secret-value"
    assert {m.provider_name for m in listed} == {"百炼主账号"}

    actions = [row.action for row in await _audits(shared) if row.actor_id == ACTOR.actor_id]
    assert actions == [
        "model_hub.model.update",
        "model_hub.model.disable",
        "model_hub.model.enable",
        "model_hub.route.update",
        "model_hub.route.test",
        "model_hub.provider.update",
    ]
    route_test = [row for row in await _audits(shared) if row.action == "model_hub.route.test"]
    assert route_test[0].summary["served_model_id"] == qmax.id
    usage = [row for row in await _usage(shared) if row.requested_target == "@chat"]
    assert [row.purpose for row in usage] == [None, CONNECTIVITY]


# --- 验收 8：有引用时删除返回 409，引用接口列全；没有引用时删除成功 ---


async def test_references_block_deletes(shared: Shared) -> None:
    async with _request(shared) as hub:
        provider = await _cloud(hub)
        target = await _llm(hub, provider.id, "qwen-target")
        primary = await _llm(hub, provider.id, "qwen-primary")
        long = await _llm(hub, provider.id, "qwen-long", long_context_upgrade_model_id=target.id)
        lonely = await _llm(hub, provider.id, "qwen-lonely")
        emb = await _embedding(hub, provider.id, "text-embedding-v4")
        space = await hub.admin.create_embedding_space(
            EmbeddingSpaceCreateIn(name="kb-space", model_id=emb.id, dims=32)
        )
        fallback = await hub.admin.create_route(
            ModelRouteCreateIn(
                alias="@fb",
                category=ModelCategory.LLM,
                primary_model_id=primary.id,
                fallback_model_ids=[target.id],
            )
        )
        eco = await hub.admin.create_route(
            ModelRouteCreateIn(
                alias="@eco",
                category=ModelCategory.LLM,
                primary_model_id=primary.id,
                economy_model_id=target.id,
            )
        )
    shared.knowledge.refs = {
        target.id: [
            ExternalReference(
                ReferenceKind.KNOWLEDGE_BASE, "kb1", "产品库", "ocr_model_or_route", target.id
            )
        ],
        "@fb": [
            ExternalReference(
                ReferenceKind.CONFIG,
                "KNOWLEDGE_OCR_DEFAULT_ROUTE",
                "KNOWLEDGE_OCR_DEFAULT_ROUTE",
                "KNOWLEDGE_OCR_DEFAULT_ROUTE",
                "@fb",
            )
        ],
        str(space.id): [
            ExternalReference(
                ReferenceKind.KNOWLEDGE_BASE, "kb1", "产品库", "space_id", str(space.id)
            )
        ],
    }

    async with _request(shared) as hub:
        model_refs = await hub.manage.model_references(target.id)
        delete_target = await _error(hub.manage.delete_model(target.id, actor=ACTOR))
        emb_refs = await hub.manage.model_references(emb.id)
        delete_emb = await _error(hub.manage.delete_model(emb.id, actor=ACTOR))
        route_refs = await hub.manage.route_references(fallback.id)
        delete_route = await _error(hub.manage.delete_route(fallback.id, actor=ACTOR))
        space_refs = await hub.manage.space_references(space.id)
        provider_refs = await hub.manage.provider_references(provider.id)
        delete_provider = await _error(hub.manage.delete_provider(provider.id, actor=ACTOR))
    assert [(r.kind, r.label, r.field) for r in model_refs.items] == [
        (ReferenceKind.ROUTE, "@eco", "economy_model_id"),
        (ReferenceKind.ROUTE, "@fb", "fallback_model_ids"),
        (ReferenceKind.MODEL, "qwen-long", "long_context_upgrade_model_id"),
        (ReferenceKind.KNOWLEDGE_BASE, "产品库", "ocr_model_or_route"),
    ]
    assert (delete_target.status_code, delete_target.detail) == (HTTPStatus.CONFLICT, "被 4 处引用")
    assert [(r.kind, r.id) for r in emb_refs.items] == [
        (ReferenceKind.EMBEDDING_SPACE, str(space.id))
    ]
    assert [r.kind for r in route_refs.items] == [ReferenceKind.CONFIG]
    assert [r.field for r in space_refs.items] == ["space_id"]
    owned = {target.id, primary.id, long.id, lonely.id, emb.id}
    assert {r.id for r in provider_refs.items} == owned
    for err in (delete_emb, delete_route, delete_provider):
        assert err.code == "MODEL_HUB_RESOURCE_IN_USE"

    async with _request(shared) as hub:
        await hub.manage.delete_model(lonely.id, actor=ACTOR)
        await hub.manage.delete_route(eco.id, actor=ACTOR)
        after = await hub.manage.model_references(target.id)
    async with shared.factory() as session:
        assert await session.get(ModelTable, lonely.id) is None
    assert [r.label for r in after.items] == ["@fb", "qwen-long", "产品库"]
    deletes = [row for row in await _audits(shared) if row.action.endswith(".delete")]
    assert [row.action for row in deletes] == ["model_hub.model.delete", "model_hub.route.delete"]


async def test_delete_provider_cascades_credentials_and_endpoints(shared: Shared) -> None:
    async with _request(shared) as hub:
        provider = await _cloud(hub, name="待删")
        cred = await hub.admin.add_credential(
            provider.id, CredentialCreateIn(label="backup", api_key="sk-good-9")
        )
    async with _request(shared) as hub:
        await hub.manage.delete_provider(provider.id, actor=ACTOR)
        err = await _error(hub.manage.provider_detail(provider.id))
    assert err.code == "PROVIDER_NOT_FOUND"
    async with shared.factory() as session:
        assert await session.get(ProviderCredentialTable, cred.id) is None
    audit = [row for row in await _audits(shared) if row.action == "model_hub.provider.delete"]
    assert audit[0].summary == {"name": "待删", "credentials": 2, "endpoints": 0}


# --- 验收 9：凭据恢复、换 Key、单测用的是这把凭据 ---


async def test_credential_enable_recovers_rotate_and_pinned_test(shared: Shared) -> None:
    async with _request(shared) as hub:
        provider = await _cloud(hub)
        primary_cred = provider.credentials[0].id
        bad = await hub.admin.add_credential(
            provider.id, CredentialCreateIn(label="backup", api_key="sk-bad-2", priority=1)
        )
        model = await _llm(hub, provider.id, "qwen-plus")
        other = await _cloud(hub, name="另一个", key="sk-good-3")
        foreign = await _llm(hub, other.id, "qwen-plus")

    async with _request(shared) as hub:
        failed = await hub.manage.test_credential(
            provider.id, bad.id, model_id=model.id, actor=ACTOR
        )
    async with _request(shared) as hub:
        listed = {c.id: c for c in (await hub.admin.list_providers())[0].credentials}
    assert failed.ok is False
    assert listed[bad.id].consecutive_failures >= 1
    assert listed[bad.id].status == CredentialStatus.INVALID
    assert listed[bad.id].last_error
    shared.key_pool.mark_failure(bad.id, ModelCredentialError("invalid api key"))

    async with _request(shared) as hub:
        enabled = await hub.manage.set_credential_enabled(
            provider.id, bad.id, enabled=True, actor=ACTOR
        )
        snap = await hub.store.get_provider(provider.id)
    assert (enabled.status, enabled.consecutive_failures) == (CredentialStatus.ENABLED, 0)
    assert enabled.cooldown_until is None and enabled.last_error  # 最近错误保留
    assert snap is not None
    recovered = next(c for c in snap.credentials if c.id == bad.id)
    assert shared.key_pool.is_available(recovered, now_utc=datetime.now(tz=UTC))

    shared.key_pool.mark_failure(bad.id, ModelCredentialError("invalid api key"))
    async with _request(shared) as hub:
        rotated = await hub.manage.rotate_credential(
            provider.id, bad.id, CredentialRotateIn(api_key="sk-good-2"), actor=ACTOR
        )
        relabeled = await hub.manage.update_credential(
            provider.id, bad.id, CredentialUpdateIn(label="备用", weight=50), actor=ACTOR
        )
        pinned = await hub.manage.test_credential(
            provider.id, bad.id, model_id=model.id, actor=ACTOR
        )
        first = await hub.manage.test_credential(
            provider.id, primary_cred, model_id=model.id, actor=ACTOR
        )
        # 单模型测试照旧按 Key 池顺序挑凭据，并补了审计
        whole = await hub.admin.test_model_connectivity(
            model.id, actor_id=ACTOR.actor_id, client_ip=ACTOR.client_ip
        )
        mismatch = await _error(
            hub.manage.test_credential(provider.id, bad.id, model_id=foreign.id, actor=ACTOR)
        )
        missing = await _error(
            hub.manage.set_credential_enabled(other.id, bad.id, enabled=False, actor=ACTOR)
        )
    assert (rotated.secret_prefix, rotated.status, rotated.last_error) == (
        "sk-go...d-2",
        CredentialStatus.ENABLED,
        None,
    )
    assert (relabeled.label, relabeled.weight) == ("备用", 50)
    assert (pinned.ok, pinned.credential_id) == (True, bad.id)
    assert (first.ok, first.credential_id) == (True, primary_cred)
    auth = [r.headers["authorization"] for r in shared.upstream.chat_calls()[-3:-1]]
    assert auth == ["Bearer sk-good-2", "Bearer sk-good-1"]
    assert (mismatch.code, missing.code) == (
        "CREDENTIAL_TEST_MODEL_MISMATCH",
        "CREDENTIAL_NOT_FOUND",
    )

    audits = await _audits(shared)
    enable_row = next(r for r in audits if r.action == "model_hub.credential.enable")
    assert enable_row.summary["status_before"] == "invalid"
    rotate_row = next(r for r in audits if r.action == "model_hub.credential.rotate")
    assert rotate_row.summary["prefix_after"] == "sk-go...d-2"
    assert "sk-good-2" not in json.dumps([r.summary for r in audits], ensure_ascii=False)
    tests = [r for r in audits if r.action == "model_hub.credential.test"]
    assert [r.summary["ok"] for r in tests] == [False, True, True]
    model_test = next(r for r in audits if r.action == "model_hub.model.test")
    assert (model_test.actor_id, model_test.ip, model_test.summary) == (
        ACTOR.actor_id,
        ACTOR.client_ip,
        {"ok": True, "category": "llm"},
    )
    usage = await _usage(shared)
    assert {row.purpose for row in usage} == {CONNECTIVITY}
    assert [(row.status, row.credential_id) for row in usage] == [
        ("error", bad.id),
        ("ok", bad.id),
        ("ok", primary_cred),
        ("ok", whole.credential_id),
    ]


# --- 验收 10：节点检查失败置为 unhealthy、规划时跳过；整组都 unhealthy 仍能用 ---


async def _self_hosted(hub: Hub) -> tuple[str, str]:
    endpoints = tuple(
        EndpointSnapshot(
            id=f"ep_{name}", provider_id="prv_sh", name=name, base_url=f"http://{host}:8000/v1"
        )
        for name, host in (("a", NODE_A), ("b", NODE_B))
    )
    await hub.repo.create_provider(
        ProviderSnapshot(
            id="prv_sh",
            preset_key="vllm",
            name="自建",
            hosting_type=HostingType.SELF_HOSTED,
            data_residency=DataResidency.INTERNAL,
            chat_protocol=ProtocolKind.OPENAI_COMPAT,
            embed_protocol=None,
            rerank_protocol=None,
            dialect=DialectKind.VLLM,
            auth_type=AuthType.BEARER,
            base_url=SELF_BASE,
            endpoints=endpoints,
        )
    )
    model = await _llm(hub, "prv_sh", "qwen3-32b")
    return "prv_sh", model.id


async def test_endpoint_check_marks_unhealthy_and_routing_falls_back(shared: Shared) -> None:
    async with _request(shared) as hub:
        provider_id, model_id = await _self_hosted(hub)

    shared.upstream.failing = {NODE_A}
    async with _request(shared) as hub:
        down = await hub.manage.check_endpoint(provider_id, "ep_a", actor=ACTOR)
        up = await hub.manage.check_endpoint(provider_id, "ep_b", actor=ACTOR)
        before = len(shared.upstream.chat_calls())
        await hub.gateway.chat(_ping(model_id))
    assert (down.status, down.last_error) == (ResourceStatus.UNHEALTHY, "HTTP 503")
    assert down.last_checked_at is not None and down.last_latency_ms is not None
    assert (up.status, up.last_error) == (ResourceStatus.ENABLED, None)
    assert [r.url.host for r in shared.upstream.chat_calls()[before:]] == [NODE_B]

    shared.upstream.failing = {NODE_A, NODE_B}
    async with _request(shared) as hub:
        assert (await hub.manage.check_endpoint(provider_id, "ep_b", actor=ACTOR)).status == (
            ResourceStatus.UNHEALTHY
        )
    shared.upstream.failing = set()
    async with _request(shared) as hub:
        before = len(shared.upstream.chat_calls())
        await hub.gateway.chat(_ping(model_id))  # 整组都 unhealthy 时退而用它们
        recovered = await hub.manage.check_endpoint(provider_id, "ep_a", actor=ACTOR)
        await hub.manage.set_endpoint_enabled(provider_id, "ep_b", enabled=False, actor=ACTOR)
        still_off = await hub.manage.check_endpoint(provider_id, "ep_b", actor=ACTOR)
    assert shared.upstream.chat_calls()[before].url.host in {NODE_A, NODE_B}
    assert recovered.status == ResourceStatus.ENABLED
    assert recovered.last_error is None
    assert still_off.status == ResourceStatus.DISABLED

    async with _request(shared) as hub:
        listed = {e.id: e for e in (await hub.admin.list_providers())[0].endpoints}
    assert listed["ep_a"].last_checked_at is not None
    async with shared.factory() as session:
        row = await session.get(ProviderEndpointTable, "ep_b")
        assert row is not None and row.status == "disabled"
    checks = [row for row in await _audits(shared) if row.action == "model_hub.endpoint.check"]
    assert [row.summary["status_after"] for row in checks] == [
        "unhealthy",
        "enabled",
        "unhealthy",
        "enabled",
        "disabled",
    ]


# --- 验收 11：向量空间不填维度时按探针结果建；超过类型上限时拒绝 ---


async def test_space_dims_are_probed_and_locked(shared: Shared) -> None:
    async with _request(shared) as hub:
        provider = await _cloud(hub)
        emb = await _embedding(hub, provider.id, "text-embedding-v4")
        big = await _embedding(hub, provider.id, BIG_MODEL)
        auto = await hub.admin.create_embedding_space(
            EmbeddingSpaceCreateIn(name="auto", model_id=emb.id)
        )
    embed_call = next(r for r in shared.upstream.requests if r.url.path.endswith("/embeddings"))
    assert auto.dims == NATIVE_DIMS
    assert "dimensions" not in json.loads(embed_call.content)

    async with _request(shared) as hub:
        too_big = await _error(
            hub.admin.create_embedding_space(EmbeddingSpaceCreateIn(name="big", model_id=big.id))
        )
    assert (too_big.status_code, too_big.code) == (
        HTTPStatus.BAD_REQUEST,
        "MODEL_SPACE_DIMS_UNSUPPORTED",
    )
    async with _request(shared) as hub:
        half = await hub.admin.create_embedding_space(
            EmbeddingSpaceCreateIn(name="big", model_id=big.id, vector_type="halfvec")
        )
        locked = await _error(
            hub.manage.update_model(emb.id, ModelUpdateIn(default_params={"dims": 64}), actor=ACTOR)
        )
        kept = await hub.manage.update_model(
            emb.id, ModelUpdateIn(default_params={"encoding_format": "float"}), actor=ACTOR
        )
    assert half.dims == BIG_DIMS
    assert (locked.status_code, locked.code) == (HTTPStatus.CONFLICT, "MODEL_HUB_FIELD_LOCKED")
    assert kept.default_params == {"encoding_format": "float"}
    usage = await _usage(shared)
    assert {row.purpose for row in usage} == {CONNECTIVITY}
    audits = [r for r in await _audits(shared) if r.action == "model_hub.embedding_space.create"]
    assert [r.summary["dims_probed"] for r in audits] == [True, True]
