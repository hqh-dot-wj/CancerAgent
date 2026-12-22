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
import { rateLimitsOf } from '../shared/rateLimits';
import { type PricingForm, pricingFormOf, pricingInput } from './pricing';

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
const ENABLED = 'enabled';
const LLM: ModelCategory = 'llm';
const VISION: ModelCapability = 'vision';
/** 预填的 default_params 缩进两格，方便在文本框里改 */
const JSON_INDENT = 2;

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
 * 供应商筛选的选项：列出模型用到的供应商。名称先取供应商列表（要 model.manage，刚改名也是新的），
 * 否则取模型自带的 provider_name（没有 model.manage 也有）。
 */
export function providerChoices(
  models: readonly ModelOut[],
  providers: readonly ProviderOut[],
): Choice[] {
  const byId = new Map(models.map((model) => [model.provider_id, model]));
  return [...byId].map(([id, model]) => ({
    value: id,
    label: modelProviderLabel(providers, model),
  }));
}

export function providerLabel(providers: readonly ProviderOut[], id: string | undefined): string {
  if (!id) {
    return '';
  }
  return providers.find((provider) => provider.id === id)?.name ?? id;
}

/** 模型的供应商名称：供应商列表里的名称、模型自带的 provider_name；表格试渲染的空行显示 id */
export function modelProviderLabel(
  providers: readonly ProviderOut[],
  model: Partial<Pick<ModelOut, 'provider_id' | 'provider_name'>>,
): string {
  const listed = providers.find((provider) => provider.id === model.provider_id)?.name;
  return listed ?? (model.provider_name || providerLabel(providers, model.provider_id));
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

export interface ModelLimits {
  maxContext: number;
  maxOutput: number;
  ttftTimeout: number;
  totalTimeout: number;
  /** 模型级限流，留空不单独限流 */
  rpm: number | null;
  burst: number | null;
}

export interface ModelForm {
  providerId: string;
  category: ModelCategory | '';
  /** 选中的推荐模型（model_name），只用于下拉回显 */
  templateName: string;
  modelName: string;
  displayName: string;
  capabilities: ModelCapability[];
  tier: ModelTier;
  /** 推荐模型可能自带（如通义万相走 DashScope 异步任务），换供应商时清掉；空串为不覆盖 */
  protocolOverride: ProtocolKind | '';
  /** 只有对话模型有：输入超出上下文、带图时升级到的模型 */
  longContextUpgradeId: string;
  visionUpgradeId: string;
  limits: ModelLimits;
  pricing: PricingForm;
  /** JSON 文本，提交前用 parseJsonObject 校验 */
  defaultParams: string;
  apiOptions: string;
}

export function modelLimitsOf(): ModelLimits {
  return {
    maxContext: DEFAULT_MAX_CONTEXT,
    maxOutput: DEFAULT_MAX_OUTPUT,
    ttftTimeout: DEFAULT_TTFT_TIMEOUT,
    totalTimeout: DEFAULT_TOTAL_TIMEOUT,
    rpm: null,
    burst: null,
  };
}

export function modelFormOf(): ModelForm {
  return {
    providerId: '',
    category: '',
    templateName: '',
    modelName: '',
    displayName: '',
    capabilities: [],
    tier: DEFAULT_TIER,
    protocolOverride: '',
    longContextUpgradeId: '',
    visionUpgradeId: '',
    limits: modelLimitsOf(),
    pricing: pricingFormOf(),
    defaultParams: '',
    apiOptions: '',
  };
}

/** 换供应商：推荐模型跟着预设变，已选的推荐和它带的协议覆盖清掉 */
export function withProvider(form: ModelForm, providerId: string): ModelForm {
  return { ...form, providerId, templateName: '', protocolOverride: '' };
}

/** 换类别：已选的推荐不属于这一类时清掉下拉回显 */
export function withCategory(
  form: ModelForm,
  category: ModelCategory,
  templates: readonly ModelTemplateOut[],
): ModelForm {
  const keep = templates.some(
    (item) => item.model_name === form.templateName && item.category === category,
  );
  return { ...form, category, templateName: keep ? form.templateName : '' };
}

/** 推荐的向量模型带默认维度时，预填 {"dims": …}；其余推荐清空 default_params */
function defaultParamsOf(template: ModelTemplateOut): string {
  const dims = template.default_dims;
  return dims ? JSON.stringify({ dims }, null, JSON_INDENT) : '';
}

/** 选推荐模型：带出类别、模型名、显示名、档位、能力、上下文长度、协议覆盖和默认参数 */
export function withTemplate(form: ModelForm, template: ModelTemplateOut): ModelForm {
  return {
    ...form,
    templateName: template.model_name,
    category: template.category,
    modelName: template.model_name,
    displayName: template.display_name,
    tier: template.tier,
    capabilities: [...template.capabilities],
    limits: { ...form.limits, maxContext: Math.max(template.max_context_tokens, MAX_CONTEXT_MIN) },
    protocolOverride: template.protocol_override ?? '',
    defaultParams: defaultParamsOf(template),
  };
}

export type UpgradeKind = 'longContext' | 'vision';

/** 升级目标：启用的对话模型；视觉升级还要有视觉能力（后端不满足时返回 MODEL_UPGRADE_TARGET_INVALID） */
export function upgradeChoices(models: readonly ModelOut[], kind: UpgradeKind): ModelOut[] {
  return models.filter(
    (model) =>
      model.category === LLM &&
      model.status === ENABLED &&
      (kind !== 'vision' || model.capabilities.includes(VISION)),
  );
}

/** 不覆盖协议时实际用的协议：向量、重排用供应商的对应协议，其余用对话协议 */
export function providerProtocolOf(
  provider: ProviderOut | undefined,
  category: ModelCategory | '',
): ProtocolKind | undefined {
  if (!provider) {
    return undefined;
  }
  if (category === 'embedding') {
    return provider.embed_protocol ?? undefined;
  }
  if (category === 'rerank') {
    return provider.rerank_protocol ?? undefined;
  }
  return provider.chat_protocol;
}

export function modelFormReady(form: ModelForm): boolean {
  return (
    form.providerId !== '' &&
    form.category !== '' &&
    form.modelName.trim() !== '' &&
    form.displayName.trim() !== ''
  );
}

export type JsonIssue = 'invalid' | 'notObject';

export type JsonObjectResult =
  { ok: true; value: Record<string, unknown> } | { ok: false; issue: JsonIssue };

/** default_params、api_options 文本框：留空为 {}；要能解析，而且是 JSON 对象（后端是 dict） */
export function parseJsonObject(text: string): JsonObjectResult {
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

/** 两个 JSON 文本框解析后的值 */
export interface ModelJson {
  defaultParams: Record<string, unknown>;
  apiOptions: Record<string, unknown>;
}

/** 选填项：限流、协议覆盖、升级模型（只有对话模型带），没填的不带 */
function optionalFields(form: ModelForm): Partial<ModelCreateIn> {
  const extra: Partial<ModelCreateIn> = {};
  const limits = rateLimitsOf(form.limits.rpm, form.limits.burst);
  if (Object.keys(limits).length > 0) {
    extra.rate_limits = limits;
  }
  if (form.protocolOverride) {
    extra.protocol_override = form.protocolOverride;
  }
  if (form.category === LLM && form.longContextUpgradeId) {
    extra.long_context_upgrade_model_id = form.longContextUpgradeId;
  }
  if (form.category === LLM && form.visionUpgradeId) {
    extra.vision_upgrade_model_id = form.visionUpgradeId;
  }
  return extra;
}

/** 新建模型的请求体；两个 JSON 文本框先用 parseJsonObject 校验 */
export function modelCreateInput(form: ModelForm, json: ModelJson): ModelCreateIn {
  return {
    provider_id: form.providerId,
    category: form.category || LLM,
    model_name: form.modelName.trim(),
    display_name: form.displayName.trim(),
    tier: form.tier,
    capabilities: [...form.capabilities],
    max_context_tokens: form.limits.maxContext,
    max_output_tokens: form.limits.maxOutput,
    ttft_timeout_seconds: form.limits.ttftTimeout,
    total_timeout_seconds: form.limits.totalTimeout,
    default_params: json.defaultParams,
    pricing: pricingInput(form.category, form.pricing),
    api_options: json.apiOptions,
    ...optionalFields(form),
  };
}
