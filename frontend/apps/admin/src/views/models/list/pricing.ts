import type { ModelCategory, ModelCreateIn } from '@/api/modelHub';

/**
 * 模型单价：按类别列出要填的几项（纯函数）。计费规则见后端
 * app/model_hub/catalog/pricing.py：Token 按百万计价；缓存输入、思考不填时按输入、输出价算；
 * 非 Token 用量（页、次、秒、字符、张）按「用量 ÷ 计价步长 × 单价」算，各类别的用量单位
 * 取自对应适配器上报的 billing_unit。
 */

export type PricingConfig = NonNullable<ModelCreateIn['pricing']>;

/** input、output、cachedInput、reasoning 是 Token 单价；unit 是按用量的单价 */
export type PriceField = 'input' | 'output' | 'cachedInput' | 'reasoning' | 'unit';

/** 非 Token 用量的单位，文案在 models.billingUnit 下 */
export type BillingUnit = 'page' | 'request' | 'second' | 'character' | 'image';

export interface PricingForm {
  input: number;
  output: number;
  /** null：按输入价 */
  cachedInput: number | null;
  /** null：按输出价 */
  reasoning: number | null;
  unit: number;
  unitScale: number;
}

export const PRICE_PRECISION = 4;
export const PRICE_STEP = 0.1;
export const UNIT_SCALE_MIN = 1;

const TOKEN_IO: readonly PriceField[] = ['input', 'output'];

/**
 * 向量、重排只上报输入 Token；文档解析（视觉模型解析时也算 Token）、语音识别、图像生成
 * 既有用量单价也可能有 Token；内容审核按次、语音合成按字符。
 */
const PRICE_FIELDS: Readonly<Record<ModelCategory, readonly PriceField[]>> = {
  llm: ['input', 'output', 'cachedInput', 'reasoning'],
  embedding: ['input'],
  rerank: ['input'],
  ocr_doc: ['unit', ...TOKEN_IO],
  moderation: ['unit'],
  speech_stt: ['unit', ...TOKEN_IO],
  speech_tts: ['unit'],
  image_gen: ['unit', ...TOKEN_IO],
};

const BILLING_UNITS: Readonly<Partial<Record<ModelCategory, BillingUnit>>> = {
  ocr_doc: 'page',
  moderation: 'request',
  speech_stt: 'second',
  speech_tts: 'character',
  image_gen: 'image',
};

/** 没选类别时先列输入、输出两项 */
export function priceFieldsOf(category: ModelCategory | ''): readonly PriceField[] {
  return category === '' ? TOKEN_IO : PRICE_FIELDS[category];
}

export function billingUnitOf(category: ModelCategory | ''): BillingUnit | undefined {
  return category === '' ? undefined : BILLING_UNITS[category];
}

export function pricingFormOf(): PricingForm {
  return { input: 0, output: 0, cachedInput: null, reasoning: null, unit: 0, unitScale: 1 };
}

/** 编辑时的初始值：读接口返回的单价 */
export function pricingFormFrom(pricing: Partial<PricingConfig> | undefined): PricingForm {
  const base = pricingFormOf();
  return {
    input: priceOf(pricing, 'input') ?? base.input,
    output: priceOf(pricing, 'output') ?? base.output,
    cachedInput: priceOf(pricing, 'cachedInput'),
    reasoning: priceOf(pricing, 'reasoning'),
    unit: priceOf(pricing, 'unit') ?? base.unit,
    unitScale: pricing?.unit_scale ?? base.unitScale,
  };
}

/** 请求体里的单价：这一类别不用的项按后端默认值（0、不填、步长 1）提交，不带上旧值 */
export function pricingInput(category: ModelCategory | '', form: PricingForm): PricingConfig {
  const shown = new Set(priceFieldsOf(category));
  const body: PricingConfig = {
    input_per_1m_cny: shown.has('input') ? form.input : 0,
    output_per_1m_cny: shown.has('output') ? form.output : 0,
    unit_price_cny: shown.has('unit') ? form.unit : 0,
    unit_scale: shown.has('unit') ? form.unitScale : 1,
  };
  if (shown.has('cachedInput') && form.cachedInput !== null) {
    body.cached_input_per_1m_cny = form.cachedInput;
  }
  if (shown.has('reasoning') && form.reasoning !== null) {
    body.reasoning_per_1m_cny = form.reasoning;
  }
  return body;
}

/** 读接口返回的单价：这一项有没有值（缓存输入、思考可能是 null） */
export function priceOf(
  pricing: Partial<PricingConfig> | undefined,
  field: PriceField,
): number | null {
  const values: Record<PriceField, number | null | undefined> = {
    input: pricing?.input_per_1m_cny,
    output: pricing?.output_per_1m_cny,
    cachedInput: pricing?.cached_input_per_1m_cny,
    reasoning: pricing?.reasoning_per_1m_cny,
    unit: pricing?.unit_price_cny,
  };
  return values[field] ?? null;
}
