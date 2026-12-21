import type {
  ModelCapability,
  ModelCategory,
  ModelCreateIn,
  ModelOut,
  ModelTemplateOut,
  ModelTier,
  ProtocolKind,
  ProviderOut,
  ProviderPresetOut,
} from '@/api/modelHub';

/**
 * 模型页的筛选、表单默认值、推荐模型带出与请求体整理（纯函数）。
 * 取值范围与默认值同后端 app/model_hub/schemas.py 的 ModelCreateIn。
 */

export const MODEL_NAME_MAX_LENGTH = 256;
export const DISPLAY_NAME_MAX_LENGTH = 128;
export const MAX_CONTEXT_MIN = 512;
export const MAX_OUTPUT_MIN = 64;
export const TTFT_TIMEOUT_MIN = 1;
export const TTFT_TIMEOUT_MAX = 300;
export const TOTAL_TIMEOUT_MIN = 5;
export const TOTAL_TIMEOUT_MAX = 1800;
const DEFAULT_MAX_CONTEXT = 32768;
const DEFAULT_MAX_OUTPUT = 4096;
const DEFAULT_TTFT_TIMEOUT = 15;
const DEFAULT_TOTAL_TIMEOUT = 180;
const DEFAULT_TIER: ModelTier = 'balanced';

export interface ModelFilters {
  category: ModelCategory | '';
  providerId: string;
}

/** 前端过滤：没选的条件不限 */
export function filterModels(models: readonly ModelOut[], filters: ModelFilters): ModelOut[] {
  return models.filter(
    (model) =>
      (filters.category === '' || model.category === filters.category) &&
      (filters.providerId === '' || model.provider_id === filters.providerId),
  );
}

export interface Choice {
  value: string;
  label: string;
}

/**
 * 供应商筛选的选项：列出模型用到的供应商。有 model.manage 时能拿到供应商列表，显示名称；
 * 没有时只有 id。
 */
export function providerChoices(
  models: readonly ModelOut[],
  providers: readonly ProviderOut[],
): Choice[] {
  const ids = [...new Set(models.map((model) => model.provider_id))];
  return ids.map((id) => ({ value: id, label: providerLabel(providers, id) }));
}

export function providerLabel(providers: readonly ProviderOut[], id: string | undefined): string {
  if (!id) {
    return '';
  }
  return providers.find((provider) => provider.id === id)?.name ?? id;
}

/** 供应商对应的预设 */
export function presetOfProvider(
  providers: readonly ProviderOut[],
  presets: readonly ProviderPresetOut[],
  providerId: string,
): ProviderPresetOut | undefined {
  const provider = providers.find((item) => item.id === providerId);
  return provider ? presets.find((preset) => preset.key === provider.preset_key) : undefined;
}

/** 「从推荐中选」的选项：预设的推荐模型，选了类别时只列这一类 */
export function templatesFor(
  preset: ProviderPresetOut | undefined,
  category: ModelCategory | '',
): ModelTemplateOut[] {
  const all = preset?.recommended_models ?? [];
  return category === '' ? [...all] : all.filter((item) => item.category === category);
}

export interface ModelForm {
  providerId: string;
  category: ModelCategory | '';
  /** 选中的推荐模型（model_name），只用于下拉回显 */
  templateName: string;
  modelName: string;
  displayName: string;
  tier: ModelTier;
  capabilities: ModelCapability[];
  maxContext: number;
  maxOutput: number;
  ttftTimeout: number;
  totalTimeout: number;
  inputPrice: number;
  outputPrice: number;
  apiOptions: string;
  /** 推荐模型自带的协议覆盖（如通义万相走 DashScope 异步任务），换供应商时清掉 */
  protocolOverride: ProtocolKind | null;
}

export function modelFormOf(): ModelForm {
  return {
    providerId: '',
    category: '',
    templateName: '',
    modelName: '',
    displayName: '',
    tier: DEFAULT_TIER,
    capabilities: [],
    maxContext: DEFAULT_MAX_CONTEXT,
    maxOutput: DEFAULT_MAX_OUTPUT,
    ttftTimeout: DEFAULT_TTFT_TIMEOUT,
    totalTimeout: DEFAULT_TOTAL_TIMEOUT,
    inputPrice: 0,
    outputPrice: 0,
    apiOptions: '',
    protocolOverride: null,
  };
}

/** 换供应商：推荐模型跟着预设变，已选的推荐和它带的协议覆盖清掉 */
export function withProvider(form: ModelForm, providerId: string): ModelForm {
  return { ...form, providerId, templateName: '', protocolOverride: null };
}

/** 选推荐模型：带出类别、模型名、显示名、档位、能力、上下文长度和协议覆盖 */
export function withTemplate(form: ModelForm, template: ModelTemplateOut): ModelForm {
  return {
    ...form,
    templateName: template.model_name,
    category: template.category,
    modelName: template.model_name,
    displayName: template.display_name,
    tier: template.tier,
    capabilities: [...template.capabilities],
    maxContext: Math.max(template.max_context_tokens, MAX_CONTEXT_MIN),
    protocolOverride: template.protocol_override ?? null,
  };
}

export function modelFormReady(form: ModelForm): boolean {
  return (
    form.providerId !== '' &&
    form.category !== '' &&
    form.modelName.trim() !== '' &&
    form.displayName.trim() !== ''
  );
}

export type ApiOptionsIssue = 'invalid' | 'notObject';

export type ApiOptionsResult =
  { ok: true; value: Record<string, unknown> } | { ok: false; issue: ApiOptionsIssue };

/** api_options 文本框：留空为 {}；要能解析，而且是 JSON 对象（后端是 dict） */
export function parseApiOptions(text: string): ApiOptionsResult {
  if (text.trim() === '') {
    return { ok: true, value: {} };
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { ok: false, issue: 'invalid' };
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    return { ok: false, issue: 'notObject' };
  }
  return { ok: true, value: parsed as Record<string, unknown> };
}

/** 新建模型的请求体；api_options 先用 parseApiOptions 校验 */
export function modelCreateInput(
  form: ModelForm,
  apiOptions: Record<string, unknown>,
): ModelCreateIn {
  const body: ModelCreateIn = {
    provider_id: form.providerId,
    category: form.category || 'llm',
    model_name: form.modelName.trim(),
    display_name: form.displayName.trim(),
    tier: form.tier,
    capabilities: [...form.capabilities],
    max_context_tokens: form.maxContext,
    max_output_tokens: form.maxOutput,
    ttft_timeout_seconds: form.ttftTimeout,
    total_timeout_seconds: form.totalTimeout,
    pricing: {
      input_per_1m_cny: form.inputPrice,
      output_per_1m_cny: form.outputPrice,
      unit_price_cny: 0,
      unit_scale: 1,
    },
    api_options: apiOptions,
  };
  if (form.protocolOverride) {
    body.protocol_override = form.protocolOverride;
  }
  return body;
}
