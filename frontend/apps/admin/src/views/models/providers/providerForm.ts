import type {
  AuthType,
  CredentialCreateIn,
  DataResidency,
  EndpointCreateIn,
  ProtocolKind,
  ProviderCreateIn,
  ProviderPresetOut,
} from '@/api/modelHub';

/**
 * 供应商页的表单默认值、预设带出与请求体整理（纯函数）。
 * 取值范围与后端 app/model_hub/schemas.py 一致，弹窗里用 min / max 表达。
 */

export const NAME_MAX_LENGTH = 128;
export const URL_MAX_LENGTH = 512;
export const LABEL_MAX_LENGTH = 128;
/** 限流的突发量上限：后端 MAX_RATE_LIMIT_BURST */
export const BURST_MAX = 1000;
export const WEIGHT_MAX = 1000;
export const DEFAULT_WEIGHT = 100;
export const PRIORITY_MAX = 100;
export const CONCURRENCY_MAX = 1024;
export const DEFAULT_CONCURRENCY = 16;
/** 添加凭据时标签留空就用它（后端 CredentialCreateIn.label 的默认值） */
export const DEFAULT_CREDENTIAL_LABEL = 'primary';

/** 百度智能云 AIP：API Key + Secret Key 两项，拼成 JSON 提交 */
export const BAIDU_AIP: AuthType = 'baidu_aip';
const NO_AUTH: AuthType = 'none';
const SELF_HOSTED = 'self_hosted';

/** 凭据输入：百度 AIP 两项都用，其余鉴权方式只用 apiKey */
export interface SecretInput {
  apiKey: string;
  secretKey: string;
}

export function emptySecret(): SecretInput {
  return { apiKey: '', secretKey: '' };
}

/** 鉴权方式为「无」（如自建的 Ollama、TEI）时不填凭据 */
export function needsSecret(authType: AuthType | ''): boolean {
  return authType !== '' && authType !== NO_AUTH;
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
  rerankUrl: string;
  proxyUrl: string;
  rpm: number | null;
  burst: number | null;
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
    rerankUrl: '',
    proxyUrl: '',
    rpm: null,
    burst: null,
  };
}

/** 选预设：带出默认地址、鉴权方式、协议、驻留和重排地址；名称、凭据、代理、限流保留 */
export function withPreset(form: ProviderForm, preset: ProviderPresetOut): ProviderForm {
  return {
    ...form,
    presetKey: preset.key,
    baseUrl: preset.default_base_url,
    authType: preset.auth_type,
    chatProtocol: preset.chat_protocol,
    dataResidency: preset.data_residency,
    rerankUrl: preset.default_rerank_url ?? '',
  };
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

/** 只带填了的限流项；都没填时后端用预设的默认限流 */
export function rateLimitsOf(rpm: number | null, burst: number | null): Record<string, number> {
  const limits: Record<string, number> = {};
  if (rpm !== null) {
    limits.rpm = rpm;
  }
  if (burst !== null) {
    limits.burst = burst;
  }
  return limits;
}

function optionalFields(form: ProviderForm): Partial<ProviderCreateIn> {
  const extra: Partial<ProviderCreateIn> = {};
  const secret = secretValue(form.authType, form.secret);
  if (secret) {
    extra.initial_api_key = secret;
  }
  if (form.rerankUrl.trim()) {
    extra.rerank_url = form.rerankUrl.trim();
  }
  if (form.proxyUrl.trim()) {
    extra.proxy_url = form.proxyUrl.trim();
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
