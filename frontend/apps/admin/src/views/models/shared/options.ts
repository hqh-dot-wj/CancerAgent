import type {
  AuthType,
  CredentialStatus,
  DataResidency,
  ModelCapability,
  ModelCategory,
  ModelTier,
  ProtocolKind,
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

/** 从严到宽：internal（只在内网）→ domestic → overseas */
export const DATA_RESIDENCIES: readonly DataResidency[] = ['internal', 'domestic', 'overseas'];

export const AUTH_TYPES: readonly AuthType[] = [
  'bearer',
  'x_api_key',
  'goog_api_key',
  'azure_api_key',
  'aws_sigv4',
  'oauth2_client_credentials',
  'baidu_aip',
  'custom_headers',
  'mtls',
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
