"""工具中心后台接口的请求上下文、工作单元、审计与幂等（docs/design/toolhub-v1.md 9.2、10 节）。

复核、绑定、HTTP 凭据、白名单（B3）的服务都拿 AdminContext：
- 读写只经 stores（AdminStores，一次请求一个工作单元）：SQL 实现绑定请求的会话，单测用
  app.dependency_overrides[admin_stores] 换成 tests/helpers/toolhub_admin_memory.py 的内存实现；
- 成功的写操作用 record_change：审计和 outbox 事件都和业务在同一个事务里；被拒绝的（400、409）
  用 rejections_audited 记一条该动作的失败审计（独立事务，请求回滚也不丢）；
- 新建接口经 create_once 支持 Idempotency-Key；请求指纹里的密钥换成带密钥的摘要。

审计的 category 是 toolhub。绑定、HTTP 凭据的事件记在智能体上（同知识库的术语记在知识库上），
操作的事件记在工具上，白名单的记在规则上。summary 里不放密钥、令牌和完整地址，只放脱敏提示。
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated, Any, Protocol

from fastapi import Depends, Request
from pydantic import BaseModel, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditSink, record_rejection
from app.core.config import Settings
from app.core.crypto import EnvelopeCipher
from app.core.errors import AppError
from app.core.idempotency import IdempotencyStore
from app.core.outbox import enqueue_outbox_event
from app.core.utils import utcnow
from app.iam.deps import AuditSinkDep, DbSessionDep, IamStoreDep, PrincipalDep, app_settings
from app.iam.ports import IamStore
from app.iam.principal import Principal
from app.iam.resource_deps import AuthorizedResource
from app.toolhub.errors import toolhub_uninitialized
from app.toolhub.execution.function_runs import FunctionExecutor
from app.toolhub.packages.ports import PackagePorts
from app.toolhub.references import ToolhubReference, ToolhubReferenceRegistry
from app.toolhub.repo.bindings import (
    BindingStore,
    CredentialStore,
    SqlBindingStore,
    SqlCredentialStore,
)
from app.toolhub.repo.egress import EgressStore, SqlEgressStore
from app.toolhub.repo.functions import FunctionStore, SqlFunctionStore
from app.toolhub.repo.operations import OperationStore, SqlOperationStore
from app.toolhub.repo.packages import PackageStore, SqlPackageStore
from app.toolhub.tables import (
    EgressRuleTable,
    HttpCredentialTable,
    InstalledToolTable,
    ToolBindingTable,
)

__all__ = [
    "ETAG_HEADER",
    "TOOLHUB_CATEGORY",
    "AdminContext",
    "AdminContextDep",
    "AdminStores",
    "AuditTarget",
    "SqlAdminStores",
    "admin_context",
    "admin_stores",
    "agent_target",
    "agent_uuid",
    "create_once",
    "find_references",
    "fingerprint",
    "record_change",
    "rejections_audited",
    "secret_digest",
    "toolhub_event",
    "toolhub_uninitialized",
    "touch",
]

TOOLHUB_CATEGORY = "toolhub"
ETAG_HEADER = "ETag"
# 记失败审计的业务规则拒绝；404、412、428 不记，403 由 IAM 的守卫或 record_denial 记
REJECTION_STATUSES = frozenset({HTTPStatus.BAD_REQUEST, HTTPStatus.CONFLICT})
_FINGERPRINT_LABEL = b"toolhub.idempotency-fingerprint"


# ---------------------------------------------------------------- 工作单元


class AdminStores(Protocol):
    """一次请求的工作单元：几组仓储共用一个事务，outbox 事件和业务写在同一个事务里。"""

    @property
    def operations(self) -> OperationStore: ...

    @property
    def bindings(self) -> BindingStore: ...

    @property
    def credentials(self) -> CredentialStore: ...

    @property
    def egress(self) -> EgressStore: ...

    @property
    def functions(self) -> FunctionStore: ...

    @property
    def packages(self) -> PackageStore: ...

    async def flush(self) -> None: ...

    async def commit(self) -> None:
        """要在请求结束之前就提交的才用：幂等新建先提交、再把结果记成已完成；装包时下载制品前先
        放开事务，提交以后再删制品（store-v1.md 7.2、7.3）。"""
        ...

    async def rollback(self) -> None:
        """只在写了制品以后失败时用：结束失败的事务，接着另开一个清理制品。"""
        ...

    async def enqueue_event(self, topic: str, payload: dict[str, Any]) -> None: ...


class SqlAdminStores:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self.operations = SqlOperationStore(session)
        self.bindings = SqlBindingStore(session)
        self.credentials = SqlCredentialStore(session)
        self.egress = SqlEgressStore(session)
        self.functions = SqlFunctionStore(session)
        self.packages = SqlPackageStore(session)

    async def flush(self) -> None:
        await self._session.flush()

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()

    async def enqueue_event(self, topic: str, payload: dict[str, Any]) -> None:
        await enqueue_outbox_event(self._session, topic=topic, payload=payload)


def touch(
    row: ToolBindingTable | HttpCredentialTable | EgressRuleTable | InstalledToolTable,
) -> None:
    """改过的行：version 加 1（ETag 跟着变），更新时间写成现在。"""
    row.version += 1
    row.updated_at = utcnow()


# ---------------------------------------------------------------- 请求上下文


@dataclass(frozen=True, slots=True)
class AdminContext:
    """一次后台请求：操作人、工作单元、审计、IAM 存储、配置，以及 app.state 上装配的几样。"""

    principal: Principal
    request: Request
    session: AsyncSession  # 只交给引用登记表查引用；本模块的读写都经 stores
    audit: AuditSink
    iam: IamStore
    settings: Settings
    stores: AdminStores
    references: ToolhubReferenceRegistry
    cipher: EnvelopeCipher | None
    idempotency: IdempotencyStore | None
    # 函数工具的试运行、analyze、发布（executor-v1.md 10.2、10.6）；没装配时为空，接口报 503
    functions: FunctionExecutor | None = None
    # 仓库、运行环境和制品（store-v1.md 第 7 节）；没装配时为空，接口报 503
    packages: PackagePorts | None = None

    def require_cipher(self) -> EnvelopeCipher:
        if self.cipher is None:
            raise toolhub_uninitialized("信封加密器未就绪")
        return self.cipher

    def require_packages(self) -> PackagePorts:
        if self.packages is None:
            raise toolhub_uninitialized("包的存储和运行环境未就绪")
        return self.packages


async def admin_stores(session: DbSessionDep) -> AdminStores:
    """请求会话上的 SQL 工作单元；单测用 dependency_overrides 换成内存实现。"""
    return SqlAdminStores(session)


AdminStoresDep = Annotated[AdminStores, Depends(admin_stores)]


def _state_of[T](request: Request, name: str, kind: type[T]) -> T | None:
    value = getattr(request.app.state, name, None)
    return value if isinstance(value, kind) else None


async def admin_context(
    request: Request,
    *,
    principal: PrincipalDep,
    session: DbSessionDep,
    audit: AuditSinkDep,
    iam: IamStoreDep,
    stores: AdminStoresDep,
) -> AdminContext:
    """只做装配：动作由路由上的守卫先校验（同一请求内 principal 有缓存）。

    引用登记表没装配时（只挂了 toolhub 的测试应用）按空表处理：一律查不到引用。
    幂等存储取 app.state.redis.idempotency，没有 Redis 时不做幂等，照常新建。
    函数工具的执行器、装包用的依赖取 app.state 上 install_toolhub_service 挂上的两份。
    """
    redis = getattr(request.app.state, "redis", None)
    idempotency = getattr(redis, "idempotency", None)
    references = _state_of(request, "toolhub_references", ToolhubReferenceRegistry)
    functions = getattr(request.app.state, "toolhub_functions", None)
    return AdminContext(
        principal=principal,
        request=request,
        session=session,
        audit=audit,
        iam=iam,
        settings=app_settings(request),
        stores=stores,
        references=references or ToolhubReferenceRegistry(),
        cipher=_state_of(request, "cipher", EnvelopeCipher),
        idempotency=idempotency if isinstance(idempotency, IdempotencyStore) else None,
        functions=functions if isinstance(functions, FunctionExecutor) else None,
        packages=_state_of(request, "toolhub_packages", PackagePorts),
    )


AdminContextDep = Annotated[AdminContext, Depends(admin_context)]


def agent_uuid(agent: AuthorizedResource) -> uuid.UUID:
    """守卫找到的智能体：解析器只认合法 UUID，这里不会失败。"""
    return uuid.UUID(agent.ref.resource_id)


async def find_references(
    ctx: AdminContext,
    *,
    binding_ids: Sequence[str] = (),
    credential_ids: Sequence[str] = (),
) -> list[ToolhubReference]:
    """当前线上版本对这些绑定、HTTP 凭据的引用（7.3）；两个都为空时不查。"""
    return await ctx.references.find_all(
        ctx.session, binding_ids=binding_ids, credential_ids=credential_ids
    )


# ---------------------------------------------------------------- 审计


@dataclass(frozen=True, slots=True)
class AuditTarget:
    """审计行的资源列。"""

    resource_type: str
    resource_id: str | None  # 新建被拒时还没有 ID
    name: str | None


def agent_target(agent: AuthorizedResource) -> AuditTarget:
    ref = agent.ref
    return AuditTarget(ref.resource_type.value, ref.resource_id, ref.name)


def toolhub_event(
    ctx: AdminContext, action: str, target: AuditTarget, summary: Mapping[str, Any]
) -> AuditEvent:
    principal = ctx.principal
    actor = AuditActor(
        actor_id=principal.user_id,
        actor_type=ActorType.USER,
        actor_name=principal.display_name,
        ip=principal.client_ip,
        user_agent=principal.user_agent,
    )
    return AuditEvent(
        action=action,
        category=TOOLHUB_CATEGORY,
        resource_type=target.resource_type,
        resource_id=target.resource_id,
        resource_name=target.name,
        summary=dict(summary),
        actor=actor,
    )


async def record_change(
    ctx: AdminContext, event: AuditEvent, *, topic: str, payload: dict[str, Any]
) -> None:
    """成功的写操作：审计和 outbox 事件（第 11 节）都和业务写在同一个事务里。"""
    await ctx.audit.record(event)
    await ctx.stores.enqueue_event(topic, payload)


@asynccontextmanager
async def rejections_audited(ctx: AdminContext, event: AuditEvent) -> AsyncIterator[None]:
    """业务规则拒绝（400、409）记一条该动作的失败审计：独立事务写入，请求随后回滚也不丢。"""
    try:
        yield
    except AppError as exc:
        if exc.status_code in REJECTION_STATUSES:
            await record_rejection(ctx.audit, event, error_code=exc.code)
        raise


# ---------------------------------------------------------------- 幂等新建


def secret_digest(settings: Settings, value: str) -> str:
    """幂等指纹里代替密钥原文：HMAC-SHA256，键由平台的会话签名密钥派生。

    不同的密钥得到不同的摘要；Redis 里的指纹即使泄露，没有平台密钥也没法逐个猜回原文。
    """
    root = settings.session_secret_key.get_secret_value().encode()
    key = hmac.new(root, _FINGERPRINT_LABEL, hashlib.sha256).digest()
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()


def fingerprint(value: object, settings: Settings) -> object:
    """请求体转成算幂等指纹用的值：SecretStr 换成 secret_digest，其余同 model_dump 的结果。

    不能直接用 model_dump(mode="json")：SecretStr 会变成 ******，不同的令牌算出同一个指纹，
    重复请求会错误地回放第一次的结果。
    """
    if isinstance(value, BaseModel):
        return fingerprint(value.model_dump(), settings)
    if isinstance(value, SecretStr):
        return secret_digest(settings, value.get_secret_value())
    if isinstance(value, dict):
        return {key: fingerprint(item, settings) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [fingerprint(item, settings) for item in value]
    return value


async def create_once[T: BaseModel](
    ctx: AdminContext,
    *,
    scope: str,
    key: str | None,
    payload: BaseModel,
    create: Callable[[], Awaitable[T]],
    model: type[T],
) -> T:
    """带 Idempotency-Key 时同一个人、同样的请求体只建一次，重复请求回放第一次的结果。

    先提交事务、再把结果记成已完成：提交失败时占位被清掉，不会回放出一个没落库的结果。
    scope 要带上路径里的父资源（如智能体 ID），同一个键用在别的智能体上不会串。
    """
    if ctx.idempotency is None or not key:
        return await create()

    async def handler() -> dict[str, Any]:
        out = await create()
        await ctx.stores.commit()
        return out.model_dump(mode="json")

    outcome = await ctx.idempotency.execute(
        scope=f"{scope}:{ctx.principal.user_id}",
        idempotency_key=key,
        request_payload=fingerprint(payload, ctx.settings),
        handler=handler,
    )
    return model.model_validate(outcome.value)
