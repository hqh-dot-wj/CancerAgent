import type { ModelOut, ModelUpdateIn } from '@/api/modelHub';
import { changedFields } from '../shared/patch';
import { rateLimitsOf } from '../shared/rateLimits';
import type { ModelForm, ModelJson } from './modelForm';
import { pricingFormFrom, pricingInput } from './pricing';

/**
 * 编辑模型（纯函数）：供应商、类别、模型名不能改，只读展示；其余项同新建。
 * 只提交改过的字段：打开时和现在的表单各整理成一份完整的请求体，比出不同的项。
 * 升级模型、协议覆盖清空时传 null；单价只影响之后的调用。
 */

const JSON_INDENT = 2;
const LLM = 'llm';

function jsonText(value: Record<string, unknown> | undefined): string {
  return value && Object.keys(value).length > 0 ? JSON.stringify(value, null, JSON_INDENT) : '';
}

export function modelFormFrom(model: ModelOut): ModelForm {
  return {
    providerId: model.provider_id,
    category: model.category,
    templateName: '',
    modelName: model.model_name,
    displayName: model.display_name,
    capabilities: [...model.capabilities],
    tier: model.tier,
    protocolOverride: model.protocol_override ?? '',
    longContextUpgradeId: model.long_context_upgrade_model_id ?? '',
    visionUpgradeId: model.vision_upgrade_model_id ?? '',
    limits: {
      maxContext: model.max_context_tokens,
      maxOutput: model.max_output_tokens,
      ttftTimeout: model.ttft_timeout_seconds,
      totalTimeout: model.total_timeout_seconds,
      rpm: model.rate_limits.rpm ?? null,
      burst: model.rate_limits.burst ?? null,
    },
    pricing: pricingFormFrom(model.pricing),
    defaultParams: jsonText(model.default_params),
    apiOptions: jsonText(model.api_options),
  };
}

/** 升级模型只有对话模型有：其余类别不带；对话模型清空时传 null */
function upgradeOf(form: ModelForm, id: string): string | null | undefined {
  if (form.category !== LLM) {
    return undefined;
  }
  return id || null;
}

/** 完整的修改请求体；必填项被清空时为 undefined（不提交） */
function modelUpdateBody(form: ModelForm, json: ModelJson): ModelUpdateIn {
  return {
    display_name: form.displayName.trim() || undefined,
    tier: form.tier,
    capabilities: [...form.capabilities],
    max_context_tokens: form.limits.maxContext,
    max_output_tokens: form.limits.maxOutput,
    ttft_timeout_seconds: form.limits.ttftTimeout,
    total_timeout_seconds: form.limits.totalTimeout,
    rate_limits: rateLimitsOf(form.limits.rpm, form.limits.burst),
    pricing: pricingInput(form.category, form.pricing),
    protocol_override: form.protocolOverride || null,
    long_context_upgrade_model_id: upgradeOf(form, form.longContextUpgradeId),
    vision_upgrade_model_id: upgradeOf(form, form.visionUpgradeId),
    default_params: json.defaultParams,
    api_options: json.apiOptions,
  };
}

/** 改过的字段；两个 JSON 文本框先用 parseJsonObject 校验 */
export function modelChanges(model: ModelOut, form: ModelForm, json: ModelJson): ModelUpdateIn {
  const original: ModelJson = {
    defaultParams: model.default_params,
    apiOptions: model.api_options ?? {},
  };
  return changedFields(
    modelUpdateBody(modelFormFrom(model), original),
    modelUpdateBody(form, json),
  );
}
