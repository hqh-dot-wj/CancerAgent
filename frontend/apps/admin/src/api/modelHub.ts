import type { components } from '@agent-platform/api-client';
import { api } from './client';

type Schemas = components['schemas'];

/** 预设：带默认地址、鉴权方式、协议和推荐模型，新建供应商时用来带出默认值 */
export type ProviderPresetOut = Schemas['ProviderPresetOut'];
export type ModelTemplateOut = Schemas['ModelTemplateOut'];
/** 供应商：credentials 只带前缀（secret_prefix），不带密钥 */
export type ProviderOut = Schemas['ProviderOut'];
export type ProviderCreateIn = Schemas['ProviderCreateIn'];
export type CredentialOut = Schemas['CredentialOut'];
export type CredentialCreateIn = Schemas['CredentialCreateIn'];
export type CredentialStatus = Schemas['CredentialStatus'];
export type EndpointOut = Schemas['EndpointOut'];
export type EndpointCreateIn = Schemas['EndpointCreateIn'];
export type ModelOut = Schemas['ModelOut'];
export type ModelCreateIn = Schemas['ModelCreateIn'];
export type ModelCategory = Schemas['ModelCategory'];
export type ModelCapability = Schemas['ModelCapability'];
export type ModelTier = Schemas['ModelTier'];
export type ConnectivityTestOut = Schemas['ConnectivityTestOut'];
/** 向量空间：模型 + 维度 + 向量类型，创建后不能改；换模型要新建空间再迁移 */
export type EmbeddingSpaceOut = Schemas['EmbeddingSpaceOut'];
export type EmbeddingSpaceCreateIn = Schemas['EmbeddingSpaceCreateIn'];
/** 路由：用 @别名 引用，主模型失败时按顺序换备用模型 */
export type ModelRouteOut = Schemas['ModelRouteOut'];
export type ModelRouteCreateIn = Schemas['ModelRouteCreateIn'];
/** 使用权列表（action=use）的一项：不含供应商、凭据、单价、限流和调用参数 */
export type UsableModelOut = Schemas['UsableModelOut'];
export type UsableRouteOut = Schemas['UsableRouteOut'];
export type ResourceStatus = Schemas['ResourceStatus'];
export type AuthType = Schemas['AuthType'];
export type HostingType = Schemas['HostingType'];
export type DataResidency = Schemas['DataResidency'];
export type ProtocolKind = Schemas['ProtocolKind'];
export type DialectKind = Schemas['DialectKind'];
export type PricingConfigIn = Schemas['PricingConfigIn'];
/** 修改接口用 PATCH：字段不传 = 不改，可空字段传 null = 清空（docs/design/model-hub-v2.md 第 6 节） */
export type ProviderUpdateIn = Schemas['ProviderUpdateIn'];
export type CredentialUpdateIn = Schemas['CredentialUpdateIn'];
export type CredentialRotateIn = Schemas['CredentialRotateIn'];
export type EndpointUpdateIn = Schemas['EndpointUpdateIn'];
export type ModelUpdateIn = Schemas['ModelUpdateIn'];
export type RouteUpdateIn = Schemas['RouteUpdateIn'];
/** 引用：删除前查、停用前提示影响面；kind 的 route、embedding_space、model 是模型中心内部的 */
export type ReferenceOut = Schemas['ReferenceOut'];
export type ReferenceKind = Schemas['ReferenceKind'];
export type ReferencesOut = Schemas['ReferencesOut'];
/** 路由测试：served_model_id 是实际落到的模型 */
export type RouteTestOut = Schemas['RouteTestOut'];

export const MODEL_HUB_PATH = '/admin/v1/model-hub';

/** 路由别名的前缀：知识库里「模型或路由」字段以它开头时是路由 */
export const ROUTE_ALIAS_PREFIX = '@';

function hubPath(suffix: string): string {
  return `${MODEL_HUB_PATH}${suffix}`;
}

function idPath(collection: string, id: string, suffix = ''): string {
  return hubPath(`/${collection}/${encodeURIComponent(id)}${suffix}`);
}

/** 以下列表接口都返回数组，不分页 */

/** 要 model.read */
export function listPresets(signal?: AbortSignal): Promise<ProviderPresetOut[]> {
  return api.request<ProviderPresetOut[]>(hubPath('/presets'), { signal });
}

/** 要 model.manage（带凭据信息） */
export function listProviders(signal?: AbortSignal): Promise<ProviderOut[]> {
  return api.request<ProviderOut[]>(hubPath('/providers'), { signal });
}

/** 要 model.manage；initial_api_key 只在这次请求里出现，后端加密保存 */
export function createProvider(body: ProviderCreateIn): Promise<ProviderOut> {
  return api.request<ProviderOut>(hubPath('/providers'), { method: 'POST', body });
}

export function addCredential(
  providerId: string,
  body: CredentialCreateIn,
): Promise<CredentialOut> {
  return api.request<CredentialOut>(idPath('providers', providerId, '/credentials'), {
    method: 'POST',
    body,
  });
}

/** 自建供应商的多个节点，按权重分流 */
export function addEndpoint(providerId: string, body: EndpointCreateIn): Promise<EndpointOut> {
  return api.request<EndpointOut>(idPath('providers', providerId, '/endpoints'), {
    method: 'POST',
    body,
  });
}

/** 要 model.read；category 不传时返回全部 */
export function listModels(category?: ModelCategory, signal?: AbortSignal): Promise<ModelOut[]> {
  return api.request<ModelOut[]>(hubPath('/models'), { query: { category }, signal });
}

export function createModel(body: ModelCreateIn): Promise<ModelOut> {
  return api.request<ModelOut>(hubPath('/models'), { method: 'POST', body });
}

/** 要 model.manage；连不通时也返回 200，ok 为假、detail 是原因 */
export function testModel(modelId: string): Promise<ConnectivityTestOut> {
  return api.request<ConnectivityTestOut>(idPath('models', modelId, '/test'), { method: 'POST' });
}

export function listEmbeddingSpaces(signal?: AbortSignal): Promise<EmbeddingSpaceOut[]> {
  return api.request<EmbeddingSpaceOut[]>(hubPath('/embedding-spaces'), { signal });
}

/** dims 不传时后端调一次向量模型，按实际返回的维度建（空间建好后不能改） */
export function createEmbeddingSpace(body: EmbeddingSpaceCreateIn): Promise<EmbeddingSpaceOut> {
  return api.request<EmbeddingSpaceOut>(hubPath('/embedding-spaces'), { method: 'POST', body });
}

export function listRoutes(signal?: AbortSignal): Promise<ModelRouteOut[]> {
  return api.request<ModelRouteOut[]>(hubPath('/routes'), { signal });
}

/**
 * 当前登录人有「使用」授权的模型、路由：只要登录，持有 model.manage 的人看到全部。
 * 停用的也列出（带 status），由调用方过滤。
 */
export function listUsableModels(signal?: AbortSignal): Promise<UsableModelOut[]> {
  return api.request<UsableModelOut[]>(hubPath('/models'), { query: { action: 'use' }, signal });
}

export function listUsableRoutes(signal?: AbortSignal): Promise<UsableRouteOut[]> {
  return api.request<UsableRouteOut[]>(hubPath('/routes'), { query: { action: 'use' }, signal });
}

export function createRoute(body: ModelRouteCreateIn): Promise<ModelRouteOut> {
  return api.request<ModelRouteOut>(hubPath('/routes'), { method: 'POST', body });
}

/*
 * 以下是 v2 的管理接口（docs/design/model-hub-v2.md 第 6 节）：
 * 写操作与引用列表都要 model.manage；模型、路由的详情要 model.read。
 */

export interface CredentialRef {
  providerId: string;
  credentialId: string;
}

export interface EndpointRef {
  providerId: string;
  endpointId: string;
}

function toggleSuffix(enabled: boolean): string {
  return enabled ? '/enable' : '/disable';
}

function credentialPath(ref: CredentialRef, suffix = ''): string {
  const id = encodeURIComponent(ref.credentialId);
  return idPath('providers', ref.providerId, `/credentials/${id}${suffix}`);
}

function endpointPath(ref: EndpointRef, suffix = ''): string {
  const id = encodeURIComponent(ref.endpointId);
  return idPath('providers', ref.providerId, `/endpoints/${id}${suffix}`);
}

/* --- 供应商 --- */

export function getProvider(providerId: string, signal?: AbortSignal): Promise<ProviderOut> {
  return api.request<ProviderOut>(idPath('providers', providerId), { signal });
}

export function updateProvider(providerId: string, body: ProviderUpdateIn): Promise<ProviderOut> {
  return api.request<ProviderOut>(idPath('providers', providerId), { method: 'PATCH', body });
}

export function setProviderEnabled(providerId: string, enabled: boolean): Promise<ProviderOut> {
  return api.request<ProviderOut>(idPath('providers', providerId, toggleSuffix(enabled)), {
    method: 'POST',
  });
}

/** 名下还有模型时 409 MODEL_HUB_RESOURCE_IN_USE；凭据、节点随供应商一起删除 */
export async function deleteProvider(providerId: string): Promise<void> {
  await api.request<unknown>(idPath('providers', providerId), { method: 'DELETE' });
}

export function listProviderReferences(
  providerId: string,
  signal?: AbortSignal,
): Promise<ReferencesOut> {
  return api.request<ReferencesOut>(idPath('providers', providerId, '/references'), { signal });
}

/* --- 凭据 --- */

export function updateCredential(
  ref: CredentialRef,
  body: CredentialUpdateIn,
): Promise<CredentialOut> {
  return api.request<CredentialOut>(credentialPath(ref), { method: 'PATCH', body });
}

/** 启用同时负责恢复：无效、额度用尽、冷却中的凭据也回到正常 */
export function setCredentialEnabled(ref: CredentialRef, enabled: boolean): Promise<CredentialOut> {
  return api.request<CredentialOut>(credentialPath(ref, toggleSuffix(enabled)), {
    method: 'POST',
  });
}

/** 换 Key：保存后立即改用新 Key，响应只带新前缀 */
export function rotateCredential(
  ref: CredentialRef,
  body: CredentialRotateIn,
): Promise<CredentialOut> {
  return api.request<CredentialOut>(credentialPath(ref, '/rotate'), { method: 'POST', body });
}

/** 用指定模型、只用这把凭据测一次；modelId 须属于这个供应商 */
export function testCredential(ref: CredentialRef, modelId: string): Promise<ConnectivityTestOut> {
  return api.request<ConnectivityTestOut>(credentialPath(ref, '/test'), {
    method: 'POST',
    query: { model_id: modelId },
  });
}

export async function deleteCredential(ref: CredentialRef): Promise<void> {
  await api.request<unknown>(credentialPath(ref), { method: 'DELETE' });
}

/* --- 节点（自建供应商） --- */

export function updateEndpoint(ref: EndpointRef, body: EndpointUpdateIn): Promise<EndpointOut> {
  return api.request<EndpointOut>(endpointPath(ref), { method: 'PATCH', body });
}

export function setEndpointEnabled(ref: EndpointRef, enabled: boolean): Promise<EndpointOut> {
  return api.request<EndpointOut>(endpointPath(ref, toggleSuffix(enabled)), { method: 'POST' });
}

/** 健康检查：写最近延迟、检查时间与错误，失败时节点置为 unhealthy */
export function checkEndpoint(ref: EndpointRef): Promise<EndpointOut> {
  return api.request<EndpointOut>(endpointPath(ref, '/check'), { method: 'POST' });
}

export async function deleteEndpoint(ref: EndpointRef): Promise<void> {
  await api.request<unknown>(endpointPath(ref), { method: 'DELETE' });
}

/* --- 模型 --- */

export function getModel(modelId: string, signal?: AbortSignal): Promise<ModelOut> {
  return api.request<ModelOut>(idPath('models', modelId), { signal });
}

/** 被向量空间引用的模型不能改 dims（409 MODEL_HUB_FIELD_LOCKED）；单价只影响之后的调用 */
export function updateModel(modelId: string, body: ModelUpdateIn): Promise<ModelOut> {
  return api.request<ModelOut>(idPath('models', modelId), { method: 'PATCH', body });
}

export function setModelEnabled(modelId: string, enabled: boolean): Promise<ModelOut> {
  return api.request<ModelOut>(idPath('models', modelId, toggleSuffix(enabled)), {
    method: 'POST',
  });
}

export async function deleteModel(modelId: string): Promise<void> {
  await api.request<unknown>(idPath('models', modelId), { method: 'DELETE' });
}

export function listModelReferences(modelId: string, signal?: AbortSignal): Promise<ReferencesOut> {
  return api.request<ReferencesOut>(idPath('models', modelId, '/references'), { signal });
}

/* --- 路由（别名、类别不能改） --- */

export function getRoute(routeId: string, signal?: AbortSignal): Promise<ModelRouteOut> {
  return api.request<ModelRouteOut>(idPath('routes', routeId), { signal });
}

export function updateRoute(routeId: string, body: RouteUpdateIn): Promise<ModelRouteOut> {
  return api.request<ModelRouteOut>(idPath('routes', routeId), { method: 'PATCH', body });
}

export function setRouteEnabled(routeId: string, enabled: boolean): Promise<ModelRouteOut> {
  return api.request<ModelRouteOut>(idPath('routes', routeId, toggleSuffix(enabled)), {
    method: 'POST',
  });
}

export async function deleteRoute(routeId: string): Promise<void> {
  await api.request<unknown>(idPath('routes', routeId), { method: 'DELETE' });
}

export function listRouteReferences(routeId: string, signal?: AbortSignal): Promise<ReferencesOut> {
  return api.request<ReferencesOut>(idPath('routes', routeId, '/references'), { signal });
}

/** 走完整规划（允许备用）测一次，看别名现在实际落到哪个模型 */
export function testRoute(routeId: string): Promise<RouteTestOut> {
  return api.request<RouteTestOut>(idPath('routes', routeId, '/test'), { method: 'POST' });
}

/* --- 向量空间（不可修改，这一轮也不能删除） --- */

export function listSpaceReferences(spaceId: number, signal?: AbortSignal): Promise<ReferencesOut> {
  return api.request<ReferencesOut>(idPath('embedding-spaces', String(spaceId), '/references'), {
    signal,
  });
}
