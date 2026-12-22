import type {
  AuthType,
  CredentialStatus,
  DataResidency,
  HostingType,
  ModelCapability,
  ModelCategory,
  ModelTier,
  ProtocolKind,
  ProviderOut,
  ResourceStatus,
} from '@/api/modelHub';
import type { StatusTone } from '@/components/common/types';

/**
 * 模型中心各页共用的枚举选项与状态颜色，取值与后端 app/model_hub/domain/enums.py 同步；
 * 下拉按这里的顺序列出，文案在 locales/models 的 models.<组>.<值> 下。
 */

export const MODEL_CATEGORIES: readonly ModelCategory[] = [
  'llm',
  'embedding',
  'rerank',
  'ocr_doc',
  'moderation',
  'speech_stt',
  'speech_tts',
  'image_gen',
];

/** 路由能用的类别：向量模型不走路由（后端返回 400 MODEL_ROUTE_CATEGORY_UNSUPPORTED） */
export const ROUTE_CATEGORIES: readonly ModelCategory[] = MODEL_CATEGORIES.filter(
  (category) => category !== 'embedding',
);

export const HOSTING_TYPES: readonly HostingType[] = [
  'domestic_cloud',
  'overseas_cloud',
  'self_hosted',
];

/** 从严到宽：internal（只在内网）→ domestic → overseas */
export const DATA_RESIDENCIES: readonly DataResidency[] = ['internal', 'domestic', 'overseas'];

/**
 * 新建时可选的鉴权方式。mtls 后端没实现（400 MODEL_AUTH_TYPE_UNSUPPORTED），不列；
 * 它的文案仍保留，给已有的数据显示用。
 */
export const AUTH_TYPES: readonly AuthType[] = [
  'bearer',
  'x_api_key',
  'goog_api_key',
  'azure_api_key',
  'aws_sigv4',
  'oauth2_client_credentials',
  'baidu_aip',
  'custom_headers',
  'none',
];

export const PROTOCOL_KINDS: readonly ProtocolKind[] = [
  'openai_compat',
  'openai_responses',
  'azure_openai',
  'anthropic_messages',
  'gemini_native',
  'cohere_rerank',
  'mineru_ocr',
  'dashscope_async',
  'baidu_doc_parse',
];

export type DialectKind = ProviderOut['dialect'];

export const DIALECTS: readonly DialectKind[] = [
  'standard',
  'qwen',
  'deepseek',
  'glm',
  'openai_reasoning',
  'vllm',
  'sglang',
  'ollama',
  'tei',
];

export const MODEL_CAPABILITIES: readonly ModelCapability[] = [
  'text',
  'vision',
  'audio_in',
  'pdf_in',
  'streaming',
  'tool_call',
  'parallel_tool_call',
  'reasoning',
  'json_object',
  'json_schema',
  'prompt_caching',
  'fim_code',
];

export const MODEL_TIERS: readonly ModelTier[] = ['flagship', 'balanced', 'economy'];

export const RESOURCE_STATUS_TONES: Readonly<Record<ResourceStatus, StatusTone>> = {
  enabled: 'success',
  disabled: 'info',
  unhealthy: 'danger',
};

export const CREDENTIAL_STATUS_TONES: Readonly<Record<CredentialStatus, StatusTone>> = {
  enabled: 'success',
  cooldown: 'warning',
  exhausted: 'danger',
  invalid: 'danger',
  disabled: 'info',
};

const RECOVERABLE: readonly CredentialStatus[] = ['cooldown', 'exhausted'];

/**
 * 凭据此刻的状态：冷却中、额度用尽过了 cooldown_until 就算恢复，按「正常」显示。
 * 后端也按这个规则换回，这里是兜底；没有 cooldown_until 时保持原状态。
 */
export function credentialStatusAt(
  status: CredentialStatus,
  cooldownUntil: string | null | undefined,
  now: number = Date.now(),
): CredentialStatus {
  if (!RECOVERABLE.includes(status) || !cooldownUntil) {
    return status;
  }
  const until = Date.parse(cooldownUntil);
  return Number.isNaN(until) || until > now ? status : 'enabled';
}
