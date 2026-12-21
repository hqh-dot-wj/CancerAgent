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
export type ResourceStatus = Schemas['ResourceStatus'];
export type AuthType = Schemas['AuthType'];
export type HostingType = Schemas['HostingType'];
export type DataResidency = Schemas['DataResidency'];
export type ProtocolKind = Schemas['ProtocolKind'];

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

/** 后端不探测维度：dims 不传时按 1024 建，必须与模型实际输出一致（空间建好后不能改） */
export function createEmbeddingSpace(body: EmbeddingSpaceCreateIn): Promise<EmbeddingSpaceOut> {
  return api.request<EmbeddingSpaceOut>(hubPath('/embedding-spaces'), { method: 'POST', body });
}

export function listRoutes(signal?: AbortSignal): Promise<ModelRouteOut[]> {
  return api.request<ModelRouteOut[]>(hubPath('/routes'), { signal });
}

export function createRoute(body: ModelRouteCreateIn): Promise<ModelRouteOut> {
  return api.request<ModelRouteOut>(hubPath('/routes'), { method: 'POST', body });
}
