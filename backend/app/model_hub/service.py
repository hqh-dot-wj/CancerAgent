"""model_hub 模块唯一对外服务门面（运行期网关调用转发 + 委托后台配置管理）。

跨模块边界契约（对齐 docs/architecture.md 第 7.1 & 7.2 节）：
- 其他业务模块（runtime / knowledge / agent 等）只允许经由本模块公开接口调用模型能力；
- 严禁外部模块绕过本门面直接读写 model_hub 的数据库表、后台管理子服务或内部适配器。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.cache import CacheClient
from app.core.crypto import EnvelopeCipher
from app.core.database import DatabaseManager
from app.core.http_client import HttpClientPool
from app.core.http_safety import HostResolver, IPNetwork
from app.core.redis import RedisManager
from app.core.storage import S3StorageClient
from app.core.telemetry import TelemetryManager
from app.model_hub.adapters import OAuth2TokenCache, default_oauth2_token_cache
from app.model_hub.admin import ModelHubManagement, ModelHubUsage
from app.model_hub.admin.references import ModelReferenceRegistry, ModelReferenceSource
from app.model_hub.admin.wiring import CoreDeps, ManagementWiring, build_subfacades
from app.model_hub.admin_service import ModelHubAdminService, mask_secret_prefix
from app.model_hub.doc_jobs import DocumentParseJobRunner, JobRunnerDeps
from app.model_hub.domain import (
    ChatRequest,
    ChatResponse,
    ChatStreamEvent,
    DocumentParseJobHandle,
    DocumentParseJobRequest,
    DocumentParseJobResult,
    DocumentParseRequest,
    DocumentParseResponse,
    EmbedRequest,
    EmbedResponse,
    MediaJobHandle,
    MediaJobSubmitRequest,
    ModelCategory,
    ModelHubAdminStore,
    ModerationRequest,
    ModerationResponse,
    RealtimeSessionRequest,
    RealtimeSessionTicket,
    RerankRequest,
    RerankResponse,
    SpeechAudioChunk,
    SpeechSynthesizeRequest,
    SpeechSynthesizeResponse,
    SpeechTranscribeRequest,
    SpeechTranscribeResponse,
)
from app.model_hub.domain.references import ExternalReference, ReferenceKind, ReferenceQuery
from app.model_hub.gateway import ModelGateway
from app.model_hub.manage_repo import SqlAlchemyManageStore
from app.model_hub.repo import (
    CachedModelHubStore,
    CatalogSnapshotCache,
    SqlAlchemyModelHubRepository,
)
from app.model_hub.routing import CredentialPoolManager, SelfHostedClusterManager
from app.model_hub.routing.capabilities import target_supports_vision
from app.model_hub.schemas import (
    ConnectivityTestOut,
    CredentialCreateIn,
    CredentialOut,
    EmbeddingSpaceCreateIn,
    EmbeddingSpaceOut,
    EndpointCreateIn,
    EndpointOut,
    ModelCreateIn,
    ModelOut,
    ModelRouteCreateIn,
    ModelRouteOut,
    ProviderCreateIn,
    ProviderOut,
    ProviderPresetOut,
)
from app.model_hub.usage_recorder import MeteredGateway
from app.model_hub.usage_repo import SqlAlchemyUsageQueryStore

__all__ = [
    "ExternalReference",
    "ManagementWiring",
    "ModelHubDeps",
    "ModelHubService",
    "ModelReferenceRegistry",
    "ModelReferenceSource",
    "ReferenceKind",
    "ReferenceQuery",
    "build_db_model_hub_service",
    "build_model_hub_service",
    "create_model_hub_runtime_state",
    "mask_secret_prefix",
]


class ModelHubService:
    """模型中心统一应用门面（运行期网关入口 + 后台管理与连通性验收委托）。

    v2 的管理操作和用量查询不再逐个写转发方法，经 management、usage 两个子门面暴露。
    """

    def __init__(
        self,
        *,
        store: ModelHubAdminStore,
        gateway: ModelGateway,
        cipher: EnvelopeCipher,
        audit_session: AsyncSession | None = None,
        allowed_cidrs: Sequence[IPNetwork] | None = None,
        require_explicit_cidr: bool = False,
        host_resolver: HostResolver | None = None,
        doc_jobs: DocumentParseJobRunner | None = None,
    ) -> None:
        self._store = store
        self._gateway = MeteredGateway(gateway, store)
        self._doc_jobs = doc_jobs
        self._core = CoreDeps(
            catalog=store,
            gateway=gateway,
            cipher=cipher,
            audit_session=audit_session,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
            host_resolver=host_resolver,
        )
        self._management, self._usage = build_subfacades(self._core, None)
        self._admin = ModelHubAdminService(
            store=store,
            gateway=gateway,
            cipher=cipher,
            audit_session=audit_session,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
            host_resolver=host_resolver,
        )

    def attach(self, wiring: ManagementWiring) -> None:
        """装上 v2 子门面要的数据库依赖；build_db_model_hub_service 构造完调用。"""
        self._management, self._usage = build_subfacades(self._core, wiring)

    @property
    def management(self) -> ModelHubManagement:
        """供应商、凭据、节点、模型、路由、向量空间的修改、启停、删除、引用与测试。"""
        return self._management

    @property
    def usage(self) -> ModelHubUsage:
        """用量的汇总、分组、趋势与明细；不判权限，由调用方负责。"""
        return self._usage

    # --- 运行期全类型模型调用契约（供 runtime / knowledge / agent / toolhub 等模块统一调用） ---

    async def chat(self, request: ChatRequest) -> ChatResponse:
        return await self._gateway.chat(request)

    def chat_stream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
        return self._gateway.chat_stream(request)

    async def embed(self, request: EmbedRequest) -> EmbedResponse:
        return await self._gateway.embed(request)

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        return await self._gateway.rerank(request)

    async def moderate(self, request: ModerationRequest) -> ModerationResponse:
        return await self._gateway.moderate(request)

    async def transcribe(self, request: SpeechTranscribeRequest) -> SpeechTranscribeResponse:
        return await self._gateway.transcribe(request)

    async def synthesize(self, request: SpeechSynthesizeRequest) -> SpeechSynthesizeResponse:
        return await self._gateway.synthesize(request)

    def synthesize_stream(
        self,
        request: SpeechSynthesizeRequest,
    ) -> AsyncIterator[SpeechAudioChunk]:
        return self._gateway.synthesize_stream(request)

    async def parse_document(self, request: DocumentParseRequest) -> DocumentParseResponse:
        return await self._gateway.parse_document(request)

    async def submit_document_parse_job(
        self,
        request: DocumentParseJobRequest,
    ) -> DocumentParseJobHandle:
        return await self._gateway.submit_document_parse_job(self._require_doc_jobs(), request)

    async def poll_document_parse_job(
        self,
        handle: DocumentParseJobHandle,
    ) -> DocumentParseJobResult:
        return await self._require_doc_jobs().poll(handle)

    def _require_doc_jobs(self) -> DocumentParseJobRunner:
        if self._doc_jobs is None:
            raise RuntimeError("未装配文档解析作业编排（用 build_db_model_hub_service 构造门面）")
        return self._doc_jobs

    async def supports_vision(self, target: str) -> bool:
        """模型 id 或路由别名按配置能否看图：本身带 vision，或配了视觉升级模型。保存设置时用。"""
        return await target_supports_vision(self._store, target)

    async def get_embedding_space(self, space_id: int) -> EmbeddingSpaceOut | None:
        """向量空间创建后不可修改，调用方可以按 id 长期缓存。"""
        snap = await self._store.get_embedding_space(space_id)
        return EmbeddingSpaceOut.model_validate(snap) if snap is not None else None

    async def submit_media_job(self, request: MediaJobSubmitRequest) -> MediaJobHandle:
        return await self._gateway.submit_media_job(request)

    async def poll_media_job(self, handle: MediaJobHandle) -> MediaJobHandle:
        return await self._gateway.poll_media_job(handle)

    async def issue_realtime_ticket(
        self,
        request: RealtimeSessionRequest,
    ) -> RealtimeSessionTicket:
        return await self._gateway.issue_realtime_ticket(request)

    # --- 后台管理面配置与连通性测试（委托给 ModelHubAdminService） ---

    def list_provider_presets(self) -> list[ProviderPresetOut]:
        return self._admin.list_provider_presets()

    async def create_provider(
        self,
        payload: ProviderCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> ProviderOut:
        return await self._admin.create_provider(
            payload,
            actor_id=actor_id,
            client_ip=client_ip,
        )

    async def list_providers(self) -> list[ProviderOut]:
        return await self._admin.list_providers()

    async def add_credential(
        self,
        provider_id: str,
        payload: CredentialCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> CredentialOut:
        return await self._admin.add_credential(
            provider_id,
            payload,
            actor_id=actor_id,
            client_ip=client_ip,
        )

    async def add_endpoint(
        self,
        provider_id: str,
        payload: EndpointCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> EndpointOut:
        return await self._admin.add_endpoint(
            provider_id,
            payload,
            actor_id=actor_id,
            client_ip=client_ip,
        )

    async def create_model(
        self,
        payload: ModelCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> ModelOut:
        return await self._admin.create_model(
            payload,
            actor_id=actor_id,
            client_ip=client_ip,
        )

    async def list_models(self, *, category: ModelCategory | None = None) -> list[ModelOut]:
        return await self._admin.list_models(category=category)

    async def create_embedding_space(
        self,
        payload: EmbeddingSpaceCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> EmbeddingSpaceOut:
        return await self._admin.create_embedding_space(
            payload,
            actor_id=actor_id,
            client_ip=client_ip,
        )

    async def list_embedding_spaces(self) -> list[EmbeddingSpaceOut]:
        return await self._admin.list_embedding_spaces()

    async def create_route(
        self,
        payload: ModelRouteCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> ModelRouteOut:
        return await self._admin.create_route(
            payload,
            actor_id=actor_id,
            client_ip=client_ip,
        )

    async def list_routes(self) -> list[ModelRouteOut]:
        return await self._admin.list_routes()

    async def test_model_connectivity(
        self, model_id: str, *, actor_id: str = "system", client_ip: str | None = None
    ) -> ConnectivityTestOut:
        return await self._admin.test_model_connectivity(
            model_id, actor_id=actor_id, client_ip=client_ip
        )


def create_model_hub_runtime_state(
    *,
    redis_mgr: RedisManager | None = None,
    cipher: EnvelopeCipher | None = None,
) -> tuple[
    CredentialPoolManager,
    SelfHostedClusterManager,
    OAuth2TokenCache,
    CatalogSnapshotCache,
]:
    """创建跨请求共享的凭证冷却池、自建槽位、OAuth2 缓存与目录快照缓存（挂载于 app.state）。"""
    redis_client = redis_mgr.client if redis_mgr is not None else None
    cache_client = redis_mgr.cache if redis_mgr is not None else None
    return (
        CredentialPoolManager(redis_client=redis_client),  # type: ignore[arg-type]
        SelfHostedClusterManager(redis_client=redis_client),  # type: ignore[arg-type]
        OAuth2TokenCache(cache=cache_client, cipher=cipher),
        CatalogSnapshotCache(ttl_seconds=5.0, redis_client=redis_client),
    )


def _gateway_from(
    deps: JobRunnerDeps,
    *,
    cache: CacheClient | None,
    storage: S3StorageClient | None,
) -> ModelGateway:
    """网关与文档解析作业共用同一组依赖，各自建自己的路由规划器与执行内核。"""
    return ModelGateway(
        store=deps.store,
        cipher=deps.cipher,
        limiter=deps.limiter,
        cache=cache,
        storage_fetcher=storage,
        storage_writer=storage,
        telemetry=deps.telemetry,
        key_pool=deps.key_pool,
        self_hosted=deps.self_hosted,
        oauth_cache=deps.oauth_cache,
        http_client_pool=deps.http_client_pool,
        allowed_cidrs=deps.allowed_cidrs,
        require_explicit_cidr=deps.require_explicit_cidr,
    )


def build_db_model_hub_service(
    *,
    db_session: AsyncSession,
    cipher: EnvelopeCipher,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    redis_mgr: RedisManager | None = None,
    storage: S3StorageClient | None = None,
    telemetry: TelemetryManager | None = None,
    key_pool: CredentialPoolManager | None = None,
    self_hosted: SelfHostedClusterManager | None = None,
    oauth_cache: OAuth2TokenCache | None = None,
    catalog_cache: CatalogSnapshotCache | None = None,
    http_client_pool: HttpClientPool | None = None,
    allowed_cidrs: Sequence[IPNetwork] | None = None,
    require_explicit_cidr: bool = False,
    references: ModelReferenceRegistry | None = None,
) -> ModelHubService:
    """在单个数据库事务会话上装配生产级 ModelHubService（计量与冷却走独立短事务）。"""
    limiter = redis_mgr.limiter if redis_mgr is not None else None
    cache = redis_mgr.cache if redis_mgr is not None else None
    base_repo = SqlAlchemyModelHubRepository(db_session, session_factory=session_factory)
    store: ModelHubAdminStore = (
        CachedModelHubStore(base_repo, catalog_cache) if catalog_cache is not None else base_repo
    )
    runner_deps = JobRunnerDeps(
        store=store,
        cipher=cipher,
        limiter=limiter,
        telemetry=telemetry,
        key_pool=key_pool,
        self_hosted=self_hosted,
        oauth_cache=oauth_cache or default_oauth2_token_cache,
        http_client_pool=http_client_pool,
        allowed_cidrs=allowed_cidrs,
        require_explicit_cidr=require_explicit_cidr,
    )
    gateway = _gateway_from(runner_deps, cache=cache, storage=storage)
    doc_jobs = DocumentParseJobRunner(runner_deps)
    service = ModelHubService(
        store=store,
        gateway=gateway,
        cipher=cipher,
        audit_session=db_session,
        allowed_cidrs=allowed_cidrs,
        require_explicit_cidr=require_explicit_cidr,
        doc_jobs=doc_jobs,
    )
    service.attach(
        ManagementWiring(
            manage_store=SqlAlchemyManageStore(db_session, invalidator=catalog_cache),
            usage_store=SqlAlchemyUsageQueryStore(db_session),
            references=references,
            key_pool=key_pool,
            oauth_cache=runner_deps.oauth_cache,
        )
    )
    return service


@dataclass(frozen=True, slots=True)
class ModelHubDeps:
    """跨请求共享的模型中心依赖。API 进程从 app.state 读，worker 进程各自构造一份。"""

    cipher: EnvelopeCipher
    session_factory: async_sessionmaker[AsyncSession] | None = None
    redis_mgr: RedisManager | None = None
    storage: S3StorageClient | None = None
    telemetry: TelemetryManager | None = None
    key_pool: CredentialPoolManager | None = None
    self_hosted: SelfHostedClusterManager | None = None
    oauth_cache: OAuth2TokenCache | None = None
    catalog_cache: CatalogSnapshotCache | None = None
    http_client_pool: HttpClientPool | None = None
    allowed_cidrs: Sequence[IPNetwork] | None = None
    require_explicit_cidr: bool = False
    # 管理面查外部引用用；worker 不需要
    model_references: ModelReferenceRegistry | None = None

    @classmethod
    def from_app_state(cls, state: Any) -> ModelHubDeps | None:
        """数据库或信封加密器没装配时返回 None，由调用方按「未初始化」处理。"""
        db = getattr(state, "db", None)
        cipher = getattr(state, "cipher", None)
        if not isinstance(db, DatabaseManager) or not isinstance(cipher, EnvelopeCipher):
            return None
        settings = getattr(state, "settings", None)
        return cls(
            cipher=cipher,
            session_factory=db.session_factory,
            redis_mgr=getattr(state, "redis", None),
            storage=getattr(state, "storage", None),
            telemetry=getattr(state, "telemetry", None),
            key_pool=getattr(state, "model_key_pool", None),
            self_hosted=getattr(state, "model_self_hosted", None),
            oauth_cache=getattr(state, "model_oauth_cache", None),
            catalog_cache=getattr(state, "model_catalog_cache", None),
            http_client_pool=getattr(state, "http_client_pool", None),
            allowed_cidrs=settings.self_hosted_cidr_list() if settings is not None else None,
            require_explicit_cidr=bool(settings is not None and settings.app_env == "prod"),
            model_references=getattr(state, "model_references", None),
        )


def build_model_hub_service(deps: ModelHubDeps, db_session: AsyncSession) -> ModelHubService:
    """在给定会话上装配门面；其他模块（知识库等）经由它拿 ModelHubService。"""
    return build_db_model_hub_service(
        db_session=db_session,
        cipher=deps.cipher,
        session_factory=deps.session_factory,
        redis_mgr=deps.redis_mgr,
        storage=deps.storage,
        telemetry=deps.telemetry,
        key_pool=deps.key_pool,
        self_hosted=deps.self_hosted,
        oauth_cache=deps.oauth_cache,
        catalog_cache=deps.catalog_cache,
        http_client_pool=deps.http_client_pool,
        allowed_cidrs=deps.allowed_cidrs,
        require_explicit_cidr=deps.require_explicit_cidr,
        references=deps.model_references,
    )
