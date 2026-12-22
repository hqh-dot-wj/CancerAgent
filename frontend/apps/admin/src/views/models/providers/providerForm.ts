import type {
  AuthType,
  CredentialCreateIn,
  DataResidency,
  EndpointCreateIn,
  HostingType,
  ProtocolKind,
  ProviderCreateIn,
  ProviderPresetOut,
} from '@/api/modelHub';
import type { DialectKind } from '../shared/options';
import { rateLimitsOf } from '../shared/rateLimits';
import { type HeaderRow, headersOf } from './headers';

/**
 * 供应商页的表单默认值、预设带出与请求体整理（纯函数）。
 * 取值范围与后端 app/model_hub/schemas.py 一致，弹窗里用 min / max 表达。
 */

export const NAME_MAX_LENGTH = 128;
export const URL_MAX_LENGTH = 512;
export const LABEL_MAX_LENGTH = 128;
export const EMBED_BATCH_MIN = 1;
export const EMBED_BATCH_MAX = 512;
export const WEIGHT_MAX = 1000;
export const DEFAULT_WEIGHT = 100;
export const PRIORITY_MAX = 100;
export const CONCURRENCY_MAX = 1024;
export const DEFAULT_CONCURRENCY = 16;
/** 添加凭据时标签留空就用它（后端 CredentialCreateIn.label 的默认值） */
export const DEFAULT_CREDENTIAL_LABEL = 'primary';

/** 百度智能云 AIP：API Key + Secret Key 两项，拼成 JSON 提交 */
export const BAIDU_AIP: AuthType = 'baidu_aip';
/** 自定义请求头：请求头本身就是凭据，不填 API Key */
export const CUSTOM_HEADERS: AuthType = 'custom_headers';
/** 不填 API Key 的鉴权方式：无（如自建的 Ollama、TEI）和自定义请求头 */
const KEYLESS: readonly AuthType[] = ['none', CUSTOM_HEADERS];
export const SELF_HOSTED: HostingType = 'self_hosted';

/** 凭据输入：百度 AIP 两项都用，其余鉴权方式只用 apiKey */
export interface SecretInput {
  apiKey: string;
  secretKey: string;
}

export function emptySecret(): SecretInput {
  return { apiKey: '', secretKey: '' };
}

/** 鉴权方式为「无」或自定义请求头时不填 API Key */
export function needsSecret(authType: AuthType | ''): boolean {
  return authType !== '' && !KEYLESS.includes(authType);
}

/**
 * 要提交的凭据：都没填时为空串；百度 AIP 只填了一项时为 undefined（不完整）。
 * 百度的格式见后端 app/model_hub/adapters/baidu_aip_auth.py 的 parse_baidu_aip_secret：
 * JSON 对象 {"api_key": …, "secret_key": …}。
 */
export function secretValue(authType: AuthType | '', input: SecretInput): string | undefined {
  if (!needsSecret(authType)) {
    return '';
  }
  const apiKey = input.apiKey.trim();
  if (authType !== BAIDU_AIP) {
    return apiKey;
  }
  const secretKey = input.secretKey.trim();
  if (apiKey === '' && secretKey === '') {
    return '';
  }
  if (apiKey === '' || secretKey === '') {
    return undefined;
  }
  return JSON.stringify({ api_key: apiKey, secret_key: secretKey });
}

export function isSelfHosted(provider: { hosting_type?: string }): boolean {
  return provider.hosting_type === SELF_HOSTED;
}

export interface ProviderForm {
  presetKey: string;
  name: string;
  baseUrl: string;
  authType: AuthType | '';
  chatProtocol: ProtocolKind | '';
  dataResidency: DataResidency | '';
  secret: SecretInput;
  /** 鉴权方式为自定义请求头时必填，其余时候是可选的附加请求头 */
  headers: HeaderRow[];
  hostingType: HostingType | '';
  embedProtocol: ProtocolKind | '';
  rerankProtocol: ProtocolKind | '';
  dialect: DialectKind | '';
  rerankUrl: string;
  proxyUrl: string;
  rpm: number | null;
  burst: number | null;
  embedBatchLimit: number | null;
}

export function providerFormOf(): ProviderForm {
  return {
    presetKey: '',
    name: '',
    baseUrl: '',
    authType: '',
    chatProtocol: '',
    dataResidency: '',
    secret: emptySecret(),
    headers: [],
    hostingType: '',
    embedProtocol: '',
    rerankProtocol: '',
    dialect: '',
    rerankUrl: '',
    proxyUrl: '',
    rpm: null,
    burst: null,
    embedBatchLimit: null,
  };
}

/**
 * 选预设：带出默认的地址、鉴权方式、各协议、方言、托管类型、驻留、重排地址和批量上限；
 * 名称、凭据、请求头、代理、限流保留。
 */
export function withPreset(form: ProviderForm, preset: ProviderPresetOut): ProviderForm {
  return {
    ...form,
    presetKey: preset.key,
    baseUrl: preset.default_base_url,
    authType: preset.auth_type,
    chatProtocol: preset.chat_protocol,
    embedProtocol: preset.embed_protocol ?? '',
    rerankProtocol: preset.rerank_protocol ?? '',
    dialect: preset.dialect,
    hostingType: preset.hosting_type,
    dataResidency: preset.data_residency,
    rerankUrl: preset.default_rerank_url ?? '',
    embedBatchLimit: preset.embed_batch_limit,
  };
}

/** 云厂商预设不能改成自建（后端 INVALID_HOSTING_TYPE_OVERRIDE），下拉里置灰 */
export function lockedHostingTypes(presetHosting: HostingType | undefined): HostingType[] {
  return presetHosting === undefined || presetHosting === SELF_HOSTED ? [] : [SELF_HOSTED];
}

/** 必填项齐全时才能提交；凭据完不完整在提交时检查，提示挂在字段下 */
export function providerFormReady(form: ProviderForm): boolean {
  const required = [
    form.presetKey,
    form.name.trim(),
    form.baseUrl.trim(),
    form.authType,
    form.chatProtocol,
    form.dataResidency,
  ];
  return required.every((value) => value !== '');
}

function trimmed(value: string): string | undefined {
  return value.trim() || undefined;
}

/** 选填的枚举、地址、批量上限：空的为 undefined，序列化时不带 */
function presetOverrides(form: ProviderForm): Partial<ProviderCreateIn> {
  return {
    hosting_type: form.hostingType || undefined,
    embed_protocol: form.embedProtocol || undefined,
    rerank_protocol: form.rerankProtocol || undefined,
    dialect: form.dialect || undefined,
    rerank_url: trimmed(form.rerankUrl),
    proxy_url: trimmed(form.proxyUrl),
    embed_batch_limit: form.embedBatchLimit ?? undefined,
  };
}

function optionalFields(form: ProviderForm): Partial<ProviderCreateIn> {
  const extra = presetOverrides(form);
  const secret = secretValue(form.authType, form.secret);
  if (secret) {
    extra.initial_api_key = secret;
  }
  const headers = headersOf(form.headers);
  if (headers) {
    extra.custom_headers = headers;
  }
  const limits = rateLimitsOf(form.rpm, form.burst);
  if (Object.keys(limits).length > 0) {
    extra.rate_limits = limits;
  }
  return extra;
}

/** 新建供应商的请求体；空的可选项不带，由后端取预设的值 */
export function providerCreateInput(form: ProviderForm): ProviderCreateIn {
  return {
    preset_key: form.presetKey,
    name: form.name.trim(),
    base_url: form.baseUrl.trim(),
    auth_type: form.authType || undefined,
    chat_protocol: form.chatProtocol || undefined,
    data_residency: form.dataResidency || undefined,
    ...optionalFields(form),
  };
}

export interface CredentialForm {
  label: string;
  secret: SecretInput;
  priority: number;
  weight: number;
}

export function credentialFormOf(): CredentialForm {
  return { label: '', secret: emptySecret(), priority: 0, weight: DEFAULT_WEIGHT };
}

/** 添加凭据的请求体；凭据为空或不完整时返回 undefined */
export function credentialCreateInput(
  form: CredentialForm,
  authType: AuthType,
): CredentialCreateIn | undefined {
  const apiKey = secretValue(authType, form.secret);
  if (!apiKey) {
    return undefined;
  }
  return {
    label: form.label.trim() || DEFAULT_CREDENTIAL_LABEL,
    api_key: apiKey,
    priority: form.priority,
    weight: form.weight,
  };
}

export interface EndpointForm {
  name: string;
  baseUrl: string;
  maxConcurrency: number;
  weight: number;
}

export function endpointFormOf(): EndpointForm {
  return { name: '', baseUrl: '', maxConcurrency: DEFAULT_CONCURRENCY, weight: DEFAULT_WEIGHT };
}

/** 添加节点的请求体；名称或地址为空时返回 undefined */
export function endpointCreateInput(form: EndpointForm): EndpointCreateIn | undefined {
  const name = form.name.trim();
  const baseUrl = form.baseUrl.trim();
  if (!name || !baseUrl) {
    return undefined;
  }
  return { name, base_url: baseUrl, max_concurrency: form.maxConcurrency, weight: form.weight };
}
