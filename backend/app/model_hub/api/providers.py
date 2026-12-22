"""供应商、凭据、节点的详情、修改、启停、删除、换 Key、测试与健康检查。

docs/design/model-hub-v2.md 第 6.2–6.4 节。全部要 model.manage：供应商详情含凭据前缀和内网节点地址。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, status

from app.model_hub.api.deps import ManagerDep, ServiceDep, actor_of, manage_guard
from app.model_hub.schemas import ConnectivityTestOut, CredentialOut, EndpointOut, ProviderOut
from app.model_hub.schemas.manage import (
    CredentialRotateIn,
    CredentialUpdateIn,
    EndpointUpdateIn,
    ProviderUpdateIn,
    ReferencesOut,
)

router = APIRouter(prefix="/providers", dependencies=[Depends(manage_guard)])

_CREDENTIAL = "/{provider_id}/credentials/{credential_id}"
_ENDPOINT = "/{provider_id}/endpoints/{endpoint_id}"


# --- 供应商 ---


@router.get("/{provider_id}", response_model=ProviderOut)
async def get_provider_endpoint(provider_id: str, service: ServiceDep) -> ProviderOut:
    return await service.management.provider_detail(provider_id)


@router.patch("/{provider_id}", response_model=ProviderOut)
async def update_provider_endpoint(
    provider_id: str, payload: ProviderUpdateIn, service: ServiceDep, admin: ManagerDep
) -> ProviderOut:
    return await service.management.update_provider(provider_id, payload, actor=actor_of(admin))


@router.post("/{provider_id}/disable", response_model=ProviderOut)
async def disable_provider_endpoint(
    provider_id: str, service: ServiceDep, admin: ManagerDep
) -> ProviderOut:
    return await service.management.set_provider_enabled(
        provider_id, enabled=False, actor=actor_of(admin)
    )


@router.post("/{provider_id}/enable", response_model=ProviderOut)
async def enable_provider_endpoint(
    provider_id: str, service: ServiceDep, admin: ManagerDep
) -> ProviderOut:
    return await service.management.set_provider_enabled(
        provider_id, enabled=True, actor=actor_of(admin)
    )


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_provider_endpoint(
    provider_id: str, service: ServiceDep, admin: ManagerDep
) -> None:
    """名下还有模型时 409 MODEL_HUB_RESOURCE_IN_USE；凭据、节点随供应商级联删除。"""
    await service.management.delete_provider(provider_id, actor=actor_of(admin))


@router.get("/{provider_id}/references", response_model=ReferencesOut)
async def provider_references_endpoint(provider_id: str, service: ServiceDep) -> ReferencesOut:
    return await service.management.provider_references(provider_id)


# --- 凭据 ---


@router.patch(_CREDENTIAL, response_model=CredentialOut)
async def update_credential_endpoint(
    *,
    provider_id: str,
    credential_id: str,
    payload: CredentialUpdateIn,
    service: ServiceDep,
    admin: ManagerDep,
) -> CredentialOut:
    return await service.management.update_credential(
        provider_id, credential_id, payload, actor=actor_of(admin)
    )


@router.post(f"{_CREDENTIAL}/disable", response_model=CredentialOut)
async def disable_credential_endpoint(
    *, provider_id: str, credential_id: str, service: ServiceDep, admin: ManagerDep
) -> CredentialOut:
    return await service.management.set_credential_enabled(
        provider_id, credential_id, enabled=False, actor=actor_of(admin)
    )


@router.post(f"{_CREDENTIAL}/enable", response_model=CredentialOut)
async def enable_credential_endpoint(
    *, provider_id: str, credential_id: str, service: ServiceDep, admin: ManagerDep
) -> CredentialOut:
    """启用同时负责恢复：无效、额度用尽、冷却中的凭据也回到正常。"""
    return await service.management.set_credential_enabled(
        provider_id, credential_id, enabled=True, actor=actor_of(admin)
    )


@router.post(f"{_CREDENTIAL}/rotate", response_model=CredentialOut)
async def rotate_credential_endpoint(
    *,
    provider_id: str,
    credential_id: str,
    payload: CredentialRotateIn,
    service: ServiceDep,
    admin: ManagerDep,
) -> CredentialOut:
    return await service.management.rotate_credential(
        provider_id, credential_id, payload, actor=actor_of(admin)
    )


@router.post(f"{_CREDENTIAL}/test", response_model=ConnectivityTestOut)
async def test_credential_endpoint(
    *,
    provider_id: str,
    credential_id: str,
    model_id: str,
    service: ServiceDep,
    admin: ManagerDep,
) -> ConnectivityTestOut:
    """用指定模型、只用这把凭据发一次最小探针；model_id 须属于这个供应商。"""
    return await service.management.test_credential(
        provider_id, credential_id, model_id=model_id, actor=actor_of(admin)
    )


@router.delete(_CREDENTIAL, status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_credential_endpoint(
    *, provider_id: str, credential_id: str, service: ServiceDep, admin: ManagerDep
) -> None:
    await service.management.delete_credential(provider_id, credential_id, actor=actor_of(admin))


# --- 节点（自建供应商） ---


@router.patch(_ENDPOINT, response_model=EndpointOut)
async def update_endpoint_endpoint(
    *,
    provider_id: str,
    endpoint_id: str,
    payload: EndpointUpdateIn,
    service: ServiceDep,
    admin: ManagerDep,
) -> EndpointOut:
    return await service.management.update_endpoint(
        provider_id, endpoint_id, payload, actor=actor_of(admin)
    )


@router.post(f"{_ENDPOINT}/disable", response_model=EndpointOut)
async def disable_endpoint_endpoint(
    *, provider_id: str, endpoint_id: str, service: ServiceDep, admin: ManagerDep
) -> EndpointOut:
    return await service.management.set_endpoint_enabled(
        provider_id, endpoint_id, enabled=False, actor=actor_of(admin)
    )


@router.post(f"{_ENDPOINT}/enable", response_model=EndpointOut)
async def enable_endpoint_endpoint(
    *, provider_id: str, endpoint_id: str, service: ServiceDep, admin: ManagerDep
) -> EndpointOut:
    return await service.management.set_endpoint_enabled(
        provider_id, endpoint_id, enabled=True, actor=actor_of(admin)
    )


@router.post(f"{_ENDPOINT}/check", response_model=EndpointOut)
async def check_endpoint_endpoint(
    *, provider_id: str, endpoint_id: str, service: ServiceDep, admin: ManagerDep
) -> EndpointOut:
    """向节点发一次健康检查，写最近延迟、检查时间与错误。"""
    return await service.management.check_endpoint(provider_id, endpoint_id, actor=actor_of(admin))


@router.delete(_ENDPOINT, status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_endpoint_endpoint(
    *, provider_id: str, endpoint_id: str, service: ServiceDep, admin: ManagerDep
) -> None:
    await service.management.delete_endpoint(provider_id, endpoint_id, actor=actor_of(admin))
