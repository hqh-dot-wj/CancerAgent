"""模型中心管理面校验与连通测试：重名 409、引用校验 400、探针只走被测渠道、停用即拒绝。"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError

from app.core.errors import AppError
from app.model_hub.admin_service import ModelHubAdminService
from app.model_hub.domain import (
    AuthType,
    CanonicalMessage,
    ChatRequest,
    CredentialStatus,
    EmbedInputKind,
    EmbedRequest,
    ModelCapability,
    ModelCategory,
    ModelGatewayError,
    ResourceStatus,
)
from app.model_hub.domain.snapshots import EmbeddingSpaceSnapshot, RouteGroupSnapshot
from app.model_hub.gateway import ModelGateway
from app.model_hub.schemas import (
    EmbeddingSpaceCreateIn,
    ModelCreateIn,
    ModelOut,
    ModelRouteCreateIn,
    ProviderCreateIn,
    ProviderOut,
)
from tests.helpers.model_hub_doc_jobs_baidu import CREDENTIAL_JSON, TOKEN, new_cipher, token_body
from tests.unit.test_model_hub_gateway_and_admin import InMemoryModelHubStore

pytestmark = pytest.mark.unit

CIPHER = new_cipher()
NATIVE_DIMS = 48
CONFIGURED_DIMS = 32
BACKUP_BASE = "https://backup.example.com/v1"
BAIDU_TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
UNIQUE_VIOLATION = "23505"
FK_VIOLATION = "23503"


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


@dataclass
class Upstream:
    """按路径应答的假上游，记下每个请求；带 sk-bad 的 Key 一律 401。"""

    requests: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if "sk-bad" in request.headers.get("authorization", ""):
            return httpx.Response(401, json={"error": {"message": "invalid api key"}})
        path = request.url.path
        if path.endswith("/embeddings"):
            body = json.loads(request.content)
            dims = body.get("dimensions", NATIVE_DIMS)
            data = [{"index": i, "embedding": [0.5] * dims} for i, _ in enumerate(body["input"])]
            return httpx.Response(200, json={"data": data, "usage": {"prompt_tokens": 1}})
        if path == "/oauth/2.0/token":
            return httpx.Response(200, json=token_body(TOKEN))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    def hosts(self) -> list[str]:
        return [r.url.host for r in self.requests]


@dataclass
class Env:
    store: InMemoryModelHubStore
    admin: ModelHubAdminService
    gateway: ModelGateway
    upstream: Upstream


def _env(
    store: InMemoryModelHubStore | None = None,
    responder: Callable[[httpx.Request], httpx.Response] | None = None,
) -> Env:
    store = store or InMemoryModelHubStore()
    upstream = Upstream()
    transport = httpx.MockTransport(responder or upstream)
    gateway = ModelGateway(
        store=store, cipher=CIPHER, host_resolver=_public_resolver, transport_override=transport
    )
    admin = ModelHubAdminService(
        store=store,
        gateway=gateway,
        cipher=CIPHER,
        host_resolver=_public_resolver,
        auth_probe_transport=transport,
    )
    return Env(store, admin, gateway, upstream)


async def _provider(env: Env, **overrides: Any) -> ProviderOut:
    fields: dict[str, Any] = {"preset_key": "qwen", "name": "百炼", "initial_api_key": "sk-good-1"}
    fields.update(overrides)
    return await env.admin.create_provider(ProviderCreateIn(**fields))


async def _model(env: Env, provider_id: str, **overrides: Any) -> ModelOut:
    fields: dict[str, Any] = {
        "provider_id": provider_id,
        "category": ModelCategory.LLM,
        "model_name": "qwen-plus",
        "display_name": "千问 Plus",
    }
    fields.update(overrides)
    return await env.admin.create_model(ModelCreateIn(**fields))


async def _error(coro: Any) -> AppError:
    with pytest.raises(AppError) as caught:
        await coro
    return caught.value


class _PgError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


def _integrity(sqlstate: str) -> IntegrityError:
    return IntegrityError("INSERT ...", {}, _PgError(sqlstate))


class RacingStore(InMemoryModelHubStore):
    """先查没查到、插入时撞上唯一约束：模拟两个请求并发建同名。"""

    def __init__(self, sqlstate: str = UNIQUE_VIOLATION) -> None:
        super().__init__()
        self.sqlstate = sqlstate

    async def create_embedding_space(self, **kwargs: Any) -> EmbeddingSpaceSnapshot:
        _ = kwargs
        raise _integrity(self.sqlstate)

    async def create_route(
        self, route: RouteGroupSnapshot, *, description: str | None = None
    ) -> RouteGroupSnapshot:
        _ = (route, description)
        raise _integrity(self.sqlstate)


# ---------------------------------------------------------------- 重名与引用校验


async def test_duplicate_space_name_is_409() -> None:
    env = _env()
    provider = await _provider(env)
    emb = await _model(env, provider.id, category=ModelCategory.EMBEDDING, model_name="emb")
    payload = EmbeddingSpaceCreateIn(name="kb-default", model_id=emb.id, dims=CONFIGURED_DIMS)
    await env.admin.create_embedding_space(payload)

    err = await _error(env.admin.create_embedding_space(payload))
    assert (err.status_code, err.code) == (HTTPStatus.CONFLICT, "MODEL_SPACE_NAME_CONFLICT")


async def test_concurrent_space_name_unique_violation_is_409() -> None:
    env = _env(RacingStore())
    provider = await _provider(env)
    emb = await _model(env, provider.id, category=ModelCategory.EMBEDDING, model_name="emb")
    payload = EmbeddingSpaceCreateIn(name="kb-default", model_id=emb.id, dims=CONFIGURED_DIMS)

    err = await _error(env.admin.create_embedding_space(payload))
    assert (err.status_code, err.code) == (HTTPStatus.CONFLICT, "MODEL_SPACE_NAME_CONFLICT")


async def test_other_integrity_errors_are_not_reported_as_conflict() -> None:
    env = _env(RacingStore(FK_VIOLATION))
    provider = await _provider(env)
    emb = await _model(env, provider.id, category=ModelCategory.EMBEDDING, model_name="emb")
    payload = EmbeddingSpaceCreateIn(name="kb-default", model_id=emb.id, dims=CONFIGURED_DIMS)

    with pytest.raises(IntegrityError):
        await env.admin.create_embedding_space(payload)


async def test_concurrent_route_alias_unique_violation_is_409() -> None:
    env = _env(RacingStore())
    provider = await _provider(env)
    llm = await _model(env, provider.id)
    payload = ModelRouteCreateIn(alias="@chat", category=ModelCategory.LLM, primary_model_id=llm.id)

    err = await _error(env.admin.create_route(payload))
    assert (err.status_code, err.code) == (HTTPStatus.CONFLICT, "MODEL_ROUTE_ALIAS_CONFLICT")


async def test_embedding_route_is_rejected() -> None:
    env = _env()
    provider = await _provider(env)
    emb = await _model(env, provider.id, category=ModelCategory.EMBEDDING, model_name="emb")
    payload = ModelRouteCreateIn(
        alias="@emb", category=ModelCategory.EMBEDDING, primary_model_id=emb.id
    )

    err = await _error(env.admin.create_route(payload))
    assert (err.status_code, err.code) == (
        HTTPStatus.BAD_REQUEST,
        "MODEL_ROUTE_CATEGORY_UNSUPPORTED",
    )
    assert env.store.routes == {}


async def test_same_model_name_conflicts_only_within_one_provider() -> None:
    env = _env()
    first = await _provider(env)
    second = await _provider(env, name="百炼备用", base_url=BACKUP_BASE)
    await _model(env, first.id)

    err = await _error(_model(env, first.id, category=ModelCategory.RERANK))
    assert (err.status_code, err.code) == (HTTPStatus.CONFLICT, "MODEL_NAME_CONFLICT")
    # 不同供应商下同名是跨渠道容灾
    assert (await _model(env, second.id)).model_name == "qwen-plus"


async def test_upgrade_targets_must_be_existing_llm_with_required_capability() -> None:
    env = _env()
    provider = await _provider(env)
    text_only = await _model(env, provider.id, model_name="qwen-long")
    vision = await _model(
        env,
        provider.id,
        model_name="qwen-vl-max",
        capabilities=[ModelCapability.TEXT, ModelCapability.VISION],
    )
    rerank = await _model(env, provider.id, category=ModelCategory.RERANK, model_name="rr")
    invalid_refs = [
        {"long_context_upgrade_model_id": "mdl_missing"},
        {"long_context_upgrade_model_id": rerank.id},
        {"vision_upgrade_model_id": text_only.id},
        {"vision_upgrade_model_id": rerank.id},
    ]
    for refs in invalid_refs:
        err = await _error(_model(env, provider.id, model_name="qwen-turbo", **refs))
        assert (err.status_code, err.code) == (
            HTTPStatus.BAD_REQUEST,
            "MODEL_UPGRADE_TARGET_INVALID",
        )

    created = await _model(
        env,
        provider.id,
        model_name="qwen-turbo",
        long_context_upgrade_model_id=text_only.id,
        vision_upgrade_model_id=vision.id,
    )
    assert created.vision_upgrade_model_id == vision.id


async def test_mtls_provider_is_rejected() -> None:
    env = _env()
    err = await _error(_provider(env, auth_type=AuthType.MTLS))
    assert (err.status_code, err.code) == (HTTPStatus.BAD_REQUEST, "MODEL_AUTH_TYPE_UNSUPPORTED")
    assert env.store.providers == {}


@pytest.mark.parametrize("headers", [None, {}, {"X-Token": " "}, {" ": "v"}])
async def test_custom_headers_provider_requires_headers(headers: dict[str, str] | None) -> None:
    env = _env()
    err = await _error(_provider(env, auth_type=AuthType.CUSTOM_HEADERS, custom_headers=headers))
    assert (err.status_code, err.code) == (
        HTTPStatus.BAD_REQUEST,
        "MODEL_CUSTOM_HEADERS_REQUIRED",
    )


async def test_custom_headers_provider_needs_no_key_and_sends_headers() -> None:
    env = _env()
    provider = await _provider(
        env,
        auth_type=AuthType.CUSTOM_HEADERS,
        custom_headers={"X-Gateway-Token": "gw-secret-1"},
        initial_api_key=None,
    )
    llm = await _model(env, provider.id)

    result = await env.admin.test_model_connectivity(llm.id)
    assert result.ok is True
    (request,) = env.upstream.requests
    assert request.headers["x-gateway-token"] == "gw-secret-1"
    assert "authorization" not in request.headers


# ---------------------------------------------------------------- 连通测试


async def test_llm_probe_uses_only_its_own_channel() -> None:
    env = _env()
    broken = await _provider(env, initial_api_key=SecretStr("sk-bad-primary"))
    backup = await _provider(env, name="百炼备用", base_url=BACKUP_BASE)
    broken_llm = await _model(env, broken.id)
    backup_llm = await _model(env, backup.id)

    failed = await env.admin.test_model_connectivity(broken_llm.id)
    assert failed.ok is False
    assert failed.detail.startswith("[MODEL_AUTH_INVALID]")
    # 同名渠道没有兜底：只请求了被测供应商
    assert env.upstream.hosts() == ["dashscope.aliyuncs.com"]

    env.upstream.requests.clear()
    passed = await env.admin.test_model_connectivity(backup_llm.id)
    assert passed.ok is True
    assert passed.credential_id == backup.credentials[0].id
    assert passed.endpoint_url == BACKUP_BASE
    assert env.upstream.hosts() == ["backup.example.com"]


async def test_runtime_chat_still_fails_over_to_sibling_channel() -> None:
    """锁渠道只在连通测试里生效，正常调用照常跨渠道容灾。"""
    env = _env()
    broken = await _provider(env, initial_api_key=SecretStr("sk-bad-primary"))
    backup = await _provider(env, name="百炼备用", base_url=BACKUP_BASE)
    broken_llm = await _model(env, broken.id)
    await _model(env, backup.id)

    resp = await env.gateway.chat(
        ChatRequest(model_or_route=broken_llm.id, messages=(CanonicalMessage.user("hi"),))
    )
    assert resp.route_trace.endpoint_url == BACKUP_BASE


@pytest.mark.parametrize(
    ("default_params", "sent", "shown"),
    [({}, None, NATIVE_DIMS), ({"dims": CONFIGURED_DIMS}, CONFIGURED_DIMS, CONFIGURED_DIMS)],
)
async def test_embedding_probe_sends_dims_only_when_configured(
    default_params: dict[str, Any], sent: int | None, shown: int
) -> None:
    env = _env()
    provider = await _provider(env)
    emb = await _model(
        env,
        provider.id,
        category=ModelCategory.EMBEDDING,
        model_name="text-embedding-v4",
        default_params=default_params,
    )

    result = await env.admin.test_model_connectivity(emb.id)
    assert result.ok is True
    assert result.detail.endswith(f": {shown}")
    (request,) = env.upstream.requests
    assert json.loads(request.content).get("dimensions") == sent


@pytest.mark.parametrize(
    "category", [ModelCategory.OCR_DOC, ModelCategory.SPEECH_STT, ModelCategory.IMAGE_GEN]
)
async def test_paid_categories_without_free_auth_check_report_unsupported(
    category: ModelCategory,
) -> None:
    env = _env()
    provider = await _provider(env)
    model = await _model(env, provider.id, category=category, model_name=f"m-{category.value}")

    result = await env.admin.test_model_connectivity(model.id)
    assert (result.ok, result.detail) == (False, "该类别暂不支持连通测试")
    assert env.upstream.requests == []


async def _baidu_ocr(env: Env) -> tuple[ProviderOut, ModelOut]:
    provider = await _provider(
        env, preset_key="baidu-aip", name="百度文档解析", initial_api_key=CREDENTIAL_JSON
    )
    model = await _model(
        env, provider.id, category=ModelCategory.OCR_DOC, model_name="paddle-vl-parser"
    )
    return provider, model


async def test_baidu_ocr_probe_only_exchanges_token() -> None:
    env = _env()
    provider, model = await _baidu_ocr(env)

    result = await env.admin.test_model_connectivity(model.id)
    assert result.ok is True
    assert result.credential_id == provider.credentials[0].id
    assert result.endpoint_url == BAIDU_TOKEN_URL
    assert [r.url.path for r in env.upstream.requests] == ["/oauth/2.0/token"]


async def test_baidu_ocr_probe_reports_bad_credentials_without_marking_them() -> None:
    def _reject(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(401, json={"error": "invalid_client"})

    env = _env(responder=_reject)
    provider, model = await _baidu_ocr(env)

    result = await env.admin.test_model_connectivity(model.id)
    assert result.ok is False
    assert result.detail.startswith("[MODEL_AUTH_INVALID]")
    saved = env.store.providers[provider.id]
    assert saved.credentials[0].status == CredentialStatus.ENABLED


async def test_auth_probe_without_usable_credential_fails() -> None:
    env = _env()
    provider, model = await _baidu_ocr(env)
    saved = env.store.providers[provider.id]
    disabled = dataclasses.replace(saved.credentials[0], status=CredentialStatus.DISABLED)
    env.store.providers[provider.id] = dataclasses.replace(saved, credentials=(disabled,))

    result = await env.admin.test_model_connectivity(model.id)
    assert (result.ok, result.detail) == (False, "没有可用凭据")
    assert env.upstream.requests == []


# ---------------------------------------------------------------- 停用即生效


@pytest.mark.parametrize("target", ["model", "provider"])
async def test_disabled_embedding_model_or_provider_is_rejected(target: str) -> None:
    env = _env()
    provider = await _provider(env)
    emb = await _model(env, provider.id, category=ModelCategory.EMBEDDING, model_name="emb")
    space = await env.admin.create_embedding_space(
        EmbeddingSpaceCreateIn(name="kb", model_id=emb.id, dims=NATIVE_DIMS)
    )
    if target == "model":
        env.store.models[emb.id] = dataclasses.replace(
            env.store.models[emb.id], status=ResourceStatus.DISABLED
        )
    else:
        env.store.providers[provider.id] = dataclasses.replace(
            env.store.providers[provider.id], status=ResourceStatus.DISABLED
        )

    with pytest.raises(ModelGatewayError) as caught:
        await env.gateway.embed(
            EmbedRequest(space_id=space.id, texts=("问",), input_kind=EmbedInputKind.QUERY)
        )
    assert (caught.value.status_code, caught.value.code) == (
        HTTPStatus.NOT_FOUND,
        "MODEL_NOT_FOUND_OR_DISABLED",
    )
    probe = await env.admin.test_model_connectivity(emb.id)
    assert probe.ok is False
    assert probe.detail.startswith("[MODEL_NOT_FOUND_OR_DISABLED]")
    assert env.upstream.requests == []
