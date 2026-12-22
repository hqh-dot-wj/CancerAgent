"""HTTP 请求节点的凭据与目标检查（docs/design/toolhub-v1.md 第 2.4、5.4、6、8.5、9.2 节）。

- 只写不读：接口只收明文，加密后存 secret_enc（AAD 是 http_credential:{id}），响应只有 hint；
- header 类的 header_name 按 5.4 的请求头规则查，不合规 400 HEADER_NOT_ALLOWED；
- 更换的 secret 写法要和凭据的 kind 一致，否则 400 CREDENTIAL_KIND_MISMATCH；
- 改目标源时要同时带 secret，否则 400 CREDENTIAL_SECRET_REQUIRED：不能不知道密钥就把它指到别处；
- 删除前查当前线上版本的引用，被引用时 409 CREDENTIAL_IN_USE；
- 目标检查交给 ToolhubService.check_http_target（8.5）：原样传地址模板，不解析域名。

审计记在智能体上（toolhub.http_credential.create、.update、.delete），summary 只有名称、类型、
allowed_origin 和脱敏提示；outbox 是 toolhub.http_credential.changed。
"""

from __future__ import annotations

from typing import Any

from app.core.etag import assert_if_match
from app.core.utils import new_prefixed_id, utcnow
from app.iam.resource_deps import AuthorizedResource
from app.toolhub.admin.context import (
    AdminContext,
    agent_target,
    agent_uuid,
    create_once,
    find_references,
    record_change,
    rejections_audited,
    toolhub_event,
    toolhub_uninitialized,
    touch,
)
from app.toolhub.enums import HttpCredentialKind, ToolhubIssueCode
from app.toolhub.errors import (
    credential_in_use,
    credential_kind_mismatch,
    credential_secret_required,
    header_not_allowed,
    http_credential_not_found,
)
from app.toolhub.execution.secrets import (
    SecretColumn,
    basic_secret,
    encrypt_secret,
    http_credential_hint,
)
from app.toolhub.schemas.common import is_http_header_allowed, row_etag
from app.toolhub.schemas.http_credentials import (
    BasicSecretIn,
    BearerSecretIn,
    HeaderCredentialCreateIn,
    HeaderSecretIn,
    HttpCredentialCreateIn,
    HttpCredentialOut,
    HttpCredentialUpdateIn,
    HttpTargetCheckIn,
    HttpTargetCheckOut,
)
from app.toolhub.service import installed_toolhub_service
from app.toolhub.tables import HTTP_CREDENTIAL_ID_PREFIX, HttpCredentialTable

__all__ = [
    "CREDENTIAL_CHANGED_TOPIC",
    "check_http_target",
    "create_credential",
    "credential_out",
    "delete_credential",
    "list_agent_credentials",
    "update_credential",
]

CREDENTIAL_CHANGED_TOPIC = "toolhub.http_credential.changed"
CREATE_ACTION = "toolhub.http_credential.create"
UPDATE_ACTION = "toolhub.http_credential.update"
DELETE_ACTION = "toolhub.http_credential.delete"
CREDENTIAL_TABLE = "http_credential"

type SecretIn = BearerSecretIn | BasicSecretIn | HeaderSecretIn
_SECRET_KINDS: dict[type[Any], HttpCredentialKind] = {
    BearerSecretIn: HttpCredentialKind.BEARER,
    BasicSecretIn: HttpCredentialKind.BASIC,
    HeaderSecretIn: HttpCredentialKind.HEADER,
}


def credential_out(row: HttpCredentialTable) -> HttpCredentialOut:
    return HttpCredentialOut(
        id=row.id,
        name=row.name,
        kind=HttpCredentialKind(row.kind),
        header_name=row.header_name,
        allowed_origin=row.allowed_origin,
        hint=row.secret_hint,
        created_at=row.created_at,
        updated_at=row.updated_at,
        etag=row_etag(CREDENTIAL_TABLE, row.id, row.version),
    )


def _plaintext(secret: SecretIn) -> str:
    """要加密的明文：bearer 是令牌，basic 是 {username, password} 的 JSON，header 是值。"""
    if isinstance(secret, BearerSecretIn):
        return secret.token.get_secret_value()
    if isinstance(secret, BasicSecretIn):
        return basic_secret(secret.username, secret.password.get_secret_value())
    return secret.value.get_secret_value()


def _seal(ctx: AdminContext, row: HttpCredentialTable, secret: SecretIn) -> None:
    """加密写进行里，hint 跟着换；旧值不留（6）。"""
    plaintext = _plaintext(secret)
    cipher = ctx.require_cipher()
    row.secret_enc = encrypt_secret(cipher, SecretColumn.HTTP_CREDENTIAL, row.id, plaintext)
    row.secret_hint = http_credential_hint(row.kind, row.header_name, plaintext)


def _changed_payload(row: HttpCredentialTable, *, deleted: bool) -> dict[str, Any]:
    return {"credential_id": row.id, "agent_id": str(row.agent_id), "deleted": deleted}


def _summary(row: HttpCredentialTable) -> dict[str, Any]:
    return {
        "credential_id": row.id,
        "name": row.name,
        "kind": row.kind,
        "header_name": row.header_name,
        "allowed_origin": row.allowed_origin,
        "hint": row.secret_hint,
    }


async def _locked(
    ctx: AdminContext, agent: AuthorizedResource, credential_id: str
) -> HttpCredentialTable:
    """凭据不属于这个智能体时和不存在一样，404。"""
    row = await ctx.stores.credentials.lock_credential(agent_uuid(agent), credential_id)
    if row is None:
        raise http_credential_not_found()
    return row


# ---------------------------------------------------------------- 列表、新建


async def list_agent_credentials(
    ctx: AdminContext, agent: AuthorizedResource
) -> list[HttpCredentialOut]:
    rows = await ctx.stores.credentials.list_credentials(agent_uuid(agent))
    return [credential_out(row) for row in rows]


async def _create(
    ctx: AdminContext, agent: AuthorizedResource, data: HttpCredentialCreateIn
) -> HttpCredentialOut:
    header_name = data.header_name if isinstance(data, HeaderCredentialCreateIn) else None
    attempt = {"name": data.name, "kind": data.kind, "allowed_origin": data.allowed_origin}
    event = toolhub_event(ctx, CREATE_ACTION, agent_target(agent), attempt)
    now = utcnow()
    row = HttpCredentialTable(
        id=new_prefixed_id(HTTP_CREDENTIAL_ID_PREFIX),
        agent_id=agent_uuid(agent),
        name=data.name,
        kind=data.kind,
        header_name=header_name,
        allowed_origin=data.allowed_origin,
        created_by=ctx.principal.user_id,
        version=1,
        created_at=now,
        updated_at=now,
    )
    async with rejections_audited(ctx, event):
        if header_name is not None and not is_http_header_allowed(header_name):
            raise header_not_allowed(header_name)
        _seal(ctx, row, data.secret)
        await ctx.stores.credentials.add_credential(row)
    event = toolhub_event(ctx, CREATE_ACTION, agent_target(agent), _summary(row))
    await record_change(
        ctx, event, topic=CREDENTIAL_CHANGED_TOPIC, payload=_changed_payload(row, deleted=False)
    )
    return credential_out(row)


async def create_credential(
    ctx: AdminContext,
    agent: AuthorizedResource,
    data: HttpCredentialCreateIn,
    idempotency_key: str | None,
) -> HttpCredentialOut:
    """带 Idempotency-Key 时同一个人、同一个智能体、同样的请求体只建一次。"""
    return await create_once(
        ctx,
        scope=f"{CREATE_ACTION}:{agent.ref.resource_id}",
        key=idempotency_key,
        payload=data,
        create=lambda: _create(ctx, agent, data),
        model=HttpCredentialOut,
    )


# ---------------------------------------------------------------- 修改、删除


def _apply(
    ctx: AdminContext, row: HttpCredentialTable, data: HttpCredentialUpdateIn
) -> dict[str, dict[str, Any]]:
    """只改真的变了的字段，返回 {字段: {old, new}}；密钥只记提示的变化。"""
    changes: dict[str, dict[str, Any]] = {}
    origin_changed = data.allowed_origin is not None and data.allowed_origin != row.allowed_origin
    if origin_changed and data.secret is None:
        raise credential_secret_required()
    if data.secret is not None:
        if _SECRET_KINDS[type(data.secret)] != row.kind:
            raise credential_kind_mismatch(f"凭据的类型是 {row.kind}，密钥要按这个类型填")
        old_hint = row.secret_hint
        _seal(ctx, row, data.secret)
        changes["hint"] = {"old": old_hint, "new": row.secret_hint}
    if data.name is not None and data.name != row.name:
        changes["name"] = {"old": row.name, "new": data.name}
        row.name = data.name
    if data.allowed_origin is not None and data.allowed_origin != row.allowed_origin:
        changes["allowed_origin"] = {"old": row.allowed_origin, "new": data.allowed_origin}
        row.allowed_origin = data.allowed_origin
    return changes


async def update_credential(
    ctx: AdminContext,
    agent: AuthorizedResource,
    credential_id: str,
    data: HttpCredentialUpdateIn,
    *,
    if_match: str | None,
) -> HttpCredentialOut:
    """改名称、更换密钥、改目标源；kind 和 header_name 不能改。没有变化时不加 version。"""
    row = await _locked(ctx, agent, credential_id)
    assert_if_match(if_match, credential_out(row).etag)
    base = {"credential_id": row.id, "name": row.name, "kind": row.kind}
    attempt = toolhub_event(ctx, UPDATE_ACTION, agent_target(agent), base)
    async with rejections_audited(ctx, attempt):
        changes = _apply(ctx, row, data)
        if changes:
            touch(row)
            await ctx.stores.credentials.save_credential(row)
    if not changes:
        return credential_out(row)
    event = toolhub_event(ctx, UPDATE_ACTION, agent_target(agent), {**base, "changes": changes})
    await record_change(
        ctx, event, topic=CREDENTIAL_CHANGED_TOPIC, payload=_changed_payload(row, deleted=False)
    )
    return credential_out(row)


async def delete_credential(
    ctx: AdminContext, agent: AuthorizedResource, credential_id: str
) -> None:
    """当前线上版本还引用它时 409 CREDENTIAL_IN_USE（带 references）。"""
    row = await _locked(ctx, agent, credential_id)
    event = toolhub_event(ctx, DELETE_ACTION, agent_target(agent), _summary(row))
    async with rejections_audited(ctx, event):
        references = await find_references(ctx, credential_ids=[row.id])
        if references:
            raise credential_in_use(references)
    await ctx.stores.credentials.delete_credential(row)
    await record_change(
        ctx, event, topic=CREDENTIAL_CHANGED_TOPIC, payload=_changed_payload(row, deleted=True)
    )


# ---------------------------------------------------------------- 目标检查


def _issue(code: str | None) -> ToolhubIssueCode | None:
    """认不出的问题码按地址不允许处理：宁可在画布上多提示一次。"""
    if code is None:
        return None
    try:
        return ToolhubIssueCode(code)
    except ValueError:
        return ToolhubIssueCode.HTTP_TARGET_NOT_ALLOWED


async def check_http_target(
    ctx: AdminContext, agent: AuthorizedResource, data: HttpTargetCheckIn
) -> HttpTargetCheckOut:
    """画布即时提示，不记审计。ToolhubService 没装配时 503。"""
    service = installed_toolhub_service(ctx.request.app.state)
    if service is None:
        raise toolhub_uninitialized("ToolhubService 未就绪")
    code = await service.check_http_target(
        data.url,
        agent_id=agent.ref.resource_id,
        credential_id=data.credential_id,
    )
    issue = _issue(code)
    return HttpTargetCheckOut(allowed=issue is None, code=issue)
