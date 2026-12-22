import type {
  CredentialOut,
  CredentialUpdateIn,
  EndpointOut,
  EndpointUpdateIn,
  ProviderOut,
  ProviderUpdateIn,
} from '@/api/modelHub';
import { changedFields, sameValue } from '../shared/patch';
import { rateLimitsOf } from '../shared/rateLimits';
import { type HeaderRow, headersOf } from './headers';
import { emptySecret, type ProviderForm } from './providerForm';

/**
 * 编辑供应商、凭据、节点（纯函数）。只提交改过的字段：打开时和现在的表单各整理成一份
 * 完整的请求体，比出不同的项（shared/patch）。可清空的项（向量与重排协议、重排地址、代理）
 * 清空时传 null。预设、托管类型、鉴权方式不能改，只读展示。
 * 请求头的值后端不返回，只回显名称（值留空）。请求头整组替换：没动过就不提交；
 * 动过就要每一行都填上值，全删掉时传 null 清空（自定义请求头鉴权不能清空，提交前检查）。
 */

/** 回显的请求头：只有名称，值留空 */
export function storedHeaders(provider: ProviderOut): HeaderRow[] {
  return provider.custom_header_names.map((name) => ({ name, value: '' }));
}

/** 请求头和打开时不一样了（改了名称、填了值、增删了行） */
export function headersTouched(provider: ProviderOut, rows: readonly HeaderRow[]): boolean {
  return !sameValue(rows, storedHeaders(provider));
}

export function providerFormFrom(provider: ProviderOut): ProviderForm {
  return {
    presetKey: provider.preset_key,
    name: provider.name,
    baseUrl: provider.base_url,
    authType: provider.auth_type,
    chatProtocol: provider.chat_protocol,
    dataResidency: provider.data_residency,
    secret: emptySecret(),
    headers: storedHeaders(provider),
    hostingType: provider.hosting_type,
    embedProtocol: provider.embed_protocol ?? '',
    rerankProtocol: provider.rerank_protocol ?? '',
    dialect: provider.dialect,
    rerankUrl: provider.rerank_url ?? '',
    proxyUrl: provider.proxy_url ?? '',
    rpm: provider.rate_limits.rpm ?? null,
    burst: provider.rate_limits.burst ?? null,
    embedBatchLimit: provider.embed_batch_limit,
  };
}

function nullable(value: string): string | null {
  return value.trim() || null;
}

/** 完整的修改请求体（不含请求头）；必填项被清空时为 undefined（不提交） */
function providerUpdateBody(form: ProviderForm): ProviderUpdateIn {
  return {
    name: form.name.trim() || undefined,
    base_url: form.baseUrl.trim() || undefined,
    chat_protocol: form.chatProtocol || undefined,
    data_residency: form.dataResidency || undefined,
    dialect: form.dialect || undefined,
    embed_protocol: form.embedProtocol || null,
    rerank_protocol: form.rerankProtocol || null,
    rerank_url: nullable(form.rerankUrl),
    proxy_url: nullable(form.proxyUrl),
    rate_limits: rateLimitsOf(form.rpm, form.burst),
    embed_batch_limit: form.embedBatchLimit ?? undefined,
  };
}

export function providerChanges(provider: ProviderOut, form: ProviderForm): ProviderUpdateIn {
  const changes = changedFields(
    providerUpdateBody(providerFormFrom(provider)),
    providerUpdateBody(form),
  );
  if (headersTouched(provider, form.headers)) {
    changes.custom_headers = headersOf(form.headers) ?? null;
  }
  return changes;
}

export interface CredentialEditForm {
  label: string;
  priority: number;
  weight: number;
}

export function credentialFormFrom(credential: CredentialOut): CredentialEditForm {
  return { label: credential.label, priority: credential.priority, weight: credential.weight };
}

function credentialUpdateBody(form: CredentialEditForm): CredentialUpdateIn {
  return { label: form.label.trim() || undefined, priority: form.priority, weight: form.weight };
}

export function credentialChanges(
  credential: CredentialOut,
  form: CredentialEditForm,
): CredentialUpdateIn {
  return changedFields(
    credentialUpdateBody(credentialFormFrom(credential)),
    credentialUpdateBody(form),
  );
}

export interface EndpointEditForm {
  name: string;
  baseUrl: string;
  maxConcurrency: number;
  weight: number;
}

export function endpointFormFrom(endpoint: EndpointOut): EndpointEditForm {
  return {
    name: endpoint.name,
    baseUrl: endpoint.base_url,
    maxConcurrency: endpoint.max_concurrency,
    weight: endpoint.weight,
  };
}

function endpointUpdateBody(form: EndpointEditForm): EndpointUpdateIn {
  return {
    name: form.name.trim() || undefined,
    base_url: form.baseUrl.trim() || undefined,
    max_concurrency: form.maxConcurrency,
    weight: form.weight,
  };
}

export function endpointChanges(endpoint: EndpointOut, form: EndpointEditForm): EndpointUpdateIn {
  return changedFields(endpointUpdateBody(endpointFormFrom(endpoint)), endpointUpdateBody(form));
}
