"""供应商、凭据、节点的详情、修改、启停、删除、换 Key、测试与健康检查（第 6.2–6.4 节）。"""

from __future__ import annotations

from app.model_hub.admin import errors
from app.model_hub.admin import updates as upd
from app.model_hub.admin.health import check_endpoint_health
from app.model_hub.admin.manage_base import Actor, ManagementBase, require, status_of
from app.model_hub.admin.references import references_out
from app.model_hub.admin_service import endpoint_to_out, mask_secret_prefix
from app.model_hub.credential_checks import validate_credential_secret
from app.model_hub.domain import CredentialStatus, HostingType, ResourceStatus
from app.model_hub.domain.references import ExternalReference, ReferenceKind
from app.model_hub.domain.snapshots import ProviderSnapshot
from app.model_hub.schemas import ConnectivityTestOut, CredentialOut, EndpointOut, ProviderOut
from app.model_hub.schemas.manage import (
    CredentialRotateIn,
    CredentialUpdateIn,
    EndpointUpdateIn,
    ProviderUpdateIn,
    ReferencesOut,
)

__all__ = ["ProviderOps"]

_PROVIDER = "provider"
_CREDENTIAL = "provider_credential"
_ENDPOINT = "provider_endpoint"


def _status_after_check(current: ResourceStatus, *, ok: bool) -> ResourceStatus:
    """失败把 enabled 置为 unhealthy，成功把 unhealthy 恢复成 enabled；disabled 不动。"""
    if current == ResourceStatus.DISABLED:
        return current
    return ResourceStatus.ENABLED if ok else ResourceStatus.UNHEALTHY


class ProviderOps(ManagementBase):
    """供应商与名下的凭据、节点。"""

    # --- 供应商 ---

    async def provider_detail(self, provider_id: str) -> ProviderOut:
        return await self._provider_out(await self._provider(provider_id))

    async def update_provider(
        self, provider_id: str, payload: ProviderUpdateIn, *, actor: Actor
    ) -> ProviderOut:
        """预设、托管类型、鉴权方式不能改；地址的出网校验和新建一致。"""
        current = await self._provider(provider_id)
        changes = upd.provider_changes(current, payload, self._policy, self._deps.cipher)
        if not changes:
            return await self._provider_out(current)
        saved = await self._store().update_provider(provider_id, changes)
        fields = sorted(changes)
        await self._audit(
            actor,
            "model_hub.provider.update",
            resource=(_PROVIDER, provider_id),
            summary={"fields": fields},
        )
        return await self._provider_out(require(saved, errors.provider_not_found(provider_id)))

    async def set_provider_enabled(
        self, provider_id: str, *, enabled: bool, actor: Actor
    ) -> ProviderOut:
        current = await self._provider(provider_id)
        status, verb = status_of(enabled)
        saved = await self._store().set_provider_status(provider_id, status)
        await self._audit(
            actor,
            f"model_hub.provider.{verb}",
            resource=(_PROVIDER, provider_id),
            summary={"status_before": current.status.value, "status_after": status.value},
        )
        return await self._provider_out(require(saved, errors.provider_not_found(provider_id)))

    async def _provider_refs(self, provider: ProviderSnapshot) -> list[ExternalReference]:
        """供应商的引用就是名下的模型。"""
        models = await self._deps.catalog.list_models()
        return [
            ExternalReference(ReferenceKind.MODEL, m.id, m.display_name, "provider_id", provider.id)
            for m in models
            if m.provider_id == provider.id
        ]

    async def delete_provider(self, provider_id: str, *, actor: Actor) -> None:
        """名下还有模型时 409；凭据、节点随供应商级联删除。"""
        current = await self._provider(provider_id)
        refs = await self._provider_refs(current)
        if refs:
            raise errors.resource_in_use(len(refs))
        await self._store().delete_provider(provider_id)
        summary = {
            "name": current.name,
            "credentials": len(current.credentials),
            "endpoints": len(current.endpoints),
        }
        resource = (_PROVIDER, provider_id)
        await self._audit(actor, "model_hub.provider.delete", resource=resource, summary=summary)

    async def provider_references(self, provider_id: str) -> ReferencesOut:
        return references_out(await self._provider_refs(await self._provider(provider_id)))

    # --- 凭据 ---

    async def update_credential(
        self, provider_id: str, credential_id: str, payload: CredentialUpdateIn, *, actor: Actor
    ) -> CredentialOut:
        _, current = await self._credential(provider_id, credential_id)
        changes = upd.credential_changes(payload)
        if not changes:
            return await self._credential_out(current)
        saved = await self._store().update_credential(credential_id, changes)
        await self._audit(
            actor,
            "model_hub.credential.update",
            resource=(_CREDENTIAL, credential_id),
            summary={"provider_id": provider_id, "fields": sorted(changes)},
        )
        found = require(saved, errors.credential_not_found(credential_id))
        return await self._credential_out(found)

    async def set_credential_enabled(
        self, provider_id: str, credential_id: str, *, enabled: bool, actor: Actor
    ) -> CredentialOut:
        """启用同时负责恢复：已停用、无效、额度用尽、冷却中都回到正常并清掉 Key 池冷却。"""
        _, current = await self._credential(provider_id, credential_id)
        store = self._store()
        if enabled:
            saved = await store.reset_credential_status(credential_id)
            await self._clear_key_state(credential_id)
        else:
            saved = await store.set_credential_status(
                credential_id, CredentialStatus.DISABLED, reset_failures=False
            )
        found = require(saved, errors.credential_not_found(credential_id))
        await self._audit(
            actor,
            f"model_hub.credential.{status_of(enabled)[1]}",
            resource=(_CREDENTIAL, credential_id),
            summary={
                "provider_id": provider_id,
                "status_before": current.status.value,
                "status_after": found.status.value,
            },
        )
        return await self._credential_out(found)

    async def rotate_credential(
        self, provider_id: str, credential_id: str, payload: CredentialRotateIn, *, actor: Actor
    ) -> CredentialOut:
        """校验同新建；重新加密、更新前缀，状态回到正常、失败计数清零。审计只记新旧前缀。"""
        provider, current = await self._credential(provider_id, credential_id)
        raw_key = payload.api_key.get_secret_value().strip()
        validate_credential_secret(
            raw_key,
            auth_type=provider.auth_type,
            is_self_hosted=provider.hosting_type == HostingType.SELF_HOSTED,
            allowed_cidrs=self._deps.allowed_cidrs,
            require_explicit_cidr=self._deps.require_explicit_cidr,
            resolver=self._deps.host_resolver,
        )
        secret_enc = self._deps.cipher.encrypt(raw_key, aad=f"provider_credential:{credential_id}")
        saved = await self._store().replace_credential_secret(
            credential_id, secret_enc=secret_enc, secret_prefix=mask_secret_prefix(raw_key)
        )
        found = require(saved, errors.credential_not_found(credential_id))
        await self._clear_key_state(credential_id)
        await self._audit(
            actor,
            "model_hub.credential.rotate",
            resource=(_CREDENTIAL, credential_id),
            summary={
                "provider_id": provider_id,
                "prefix_before": current.secret_prefix,
                "prefix_after": found.secret_prefix,
            },
        )
        return await self._credential_out(found)

    async def test_credential(
        self, provider_id: str, credential_id: str, *, model_id: str, actor: Actor
    ) -> ConnectivityTestOut:
        provider, cred = await self._credential(provider_id, credential_id)
        model = await self._model(model_id)
        if model.provider_id != provider_id:
            raise errors.bad_request(
                "CREDENTIAL_TEST_MODEL_MISMATCH",
                "测试用的模型不属于这个供应商",
                f"模型 {model.display_name} 不在供应商 {provider.name} 下",
            )
        result = await self._probes.test_credential(provider, cred, model)
        await self._audit(
            actor,
            "model_hub.credential.test",
            resource=(_CREDENTIAL, credential_id),
            summary={"provider_id": provider_id, "model_id": model_id, "ok": result.ok},
        )
        return result

    async def delete_credential(
        self, provider_id: str, credential_id: str, *, actor: Actor
    ) -> None:
        """不查引用：流水里留着 credential_id，历史照样能查。"""
        _, current = await self._credential(provider_id, credential_id)
        await self._store().delete_credential(credential_id)
        await self._clear_key_state(credential_id)
        await self._audit(
            actor,
            "model_hub.credential.delete",
            resource=(_CREDENTIAL, credential_id),
            summary={"provider_id": provider_id, "label": current.label},
        )

    # --- 节点（自建供应商） ---

    async def update_endpoint(
        self, provider_id: str, endpoint_id: str, payload: EndpointUpdateIn, *, actor: Actor
    ) -> EndpointOut:
        provider, current = await self._endpoint(provider_id, endpoint_id)
        changes = upd.endpoint_changes(provider, payload, self._policy)
        if not changes:
            return await self._endpoint_out(current)
        saved = await self._store().update_endpoint(endpoint_id, changes)
        await self._audit(
            actor,
            "model_hub.endpoint.update",
            resource=(_ENDPOINT, endpoint_id),
            summary={"provider_id": provider_id, "fields": sorted(changes)},
        )
        return await self._endpoint_out(require(saved, errors.endpoint_not_found(endpoint_id)))

    async def set_endpoint_enabled(
        self, provider_id: str, endpoint_id: str, *, enabled: bool, actor: Actor
    ) -> EndpointOut:
        _, current = await self._endpoint(provider_id, endpoint_id)
        status, verb = status_of(enabled)
        saved = await self._store().set_endpoint_status(endpoint_id, status)
        await self._audit(
            actor,
            f"model_hub.endpoint.{verb}",
            resource=(_ENDPOINT, endpoint_id),
            summary={
                "provider_id": provider_id,
                "status_before": current.status.value,
                "status_after": status.value,
            },
        )
        return await self._endpoint_out(require(saved, errors.endpoint_not_found(endpoint_id)))

    async def check_endpoint(
        self, provider_id: str, endpoint_id: str, *, actor: Actor
    ) -> EndpointOut:
        """向 {base_url}/models 发一次 GET，写最近延迟、检查时间与错误。"""
        provider, current = await self._endpoint(provider_id, endpoint_id)
        result = await check_endpoint_health(provider, current, self._deps.cipher, self._health)
        status = _status_after_check(current.status, ok=result.ok)
        saved = await self._store().record_endpoint_check(endpoint_id, result.health, status)
        await self._audit(
            actor,
            "model_hub.endpoint.check",
            resource=(_ENDPOINT, endpoint_id),
            summary={
                "provider_id": provider_id,
                "ok": result.ok,
                "status_before": current.status.value,
                "status_after": status.value,
            },
        )
        found = require(saved, errors.endpoint_not_found(endpoint_id))
        return endpoint_to_out(found, result.health)

    async def delete_endpoint(self, provider_id: str, endpoint_id: str, *, actor: Actor) -> None:
        _, current = await self._endpoint(provider_id, endpoint_id)
        await self._store().delete_endpoint(endpoint_id)
        await self._audit(
            actor,
            "model_hub.endpoint.delete",
            resource=(_ENDPOINT, endpoint_id),
            summary={"provider_id": provider_id, "name": current.name},
        )
