/**
 * 模型中心各页测试共用的数据与操作（只给 *.test.ts 用）。
 */
import { vi } from 'vitest';
import type {
  CredentialOut,
  EmbeddingSpaceOut,
  EndpointOut,
  ModelOut,
  ModelRouteOut,
  ModelTemplateOut,
  ProviderOut,
  ProviderPresetOut,
} from '@/api/modelHub';
import { flush } from '@/testing';

const CONTEXT = 32768;
const OUTPUT = 4096;
const TTFT = 15;
const TOTAL = 180;
const WEIGHT = 100;
const BATCH = 32;
const DIMS = 1024;
const CONCURRENCY = 16;

export function template(
  modelName: string,
  extra: Partial<ModelTemplateOut> = {},
): ModelTemplateOut {
  return {
    model_name: modelName,
    display_name: `推荐 ${modelName}`,
    category: 'llm',
    tier: 'balanced',
    max_context_tokens: CONTEXT,
    capabilities: ['text'],
    ...extra,
  };
}

export function preset(key: string, extra: Partial<ProviderPresetOut> = {}): ProviderPresetOut {
  return {
    key,
    display_name: `预设 ${key}`,
    hosting_type: 'domestic_cloud',
    data_residency: 'domestic',
    chat_protocol: 'openai_compat',
    dialect: 'standard',
    auth_type: 'bearer',
    default_base_url: `https://${key}.example.com/v1`,
    embed_batch_limit: BATCH,
    recommended_models: [],
    ...extra,
  };
}

export function credential(id: string, extra: Partial<CredentialOut> = {}): CredentialOut {
  return {
    id,
    provider_id: 'prv_1',
    label: 'primary',
    secret_prefix: 'sk-ab…',
    weight: WEIGHT,
    priority: 0,
    status: 'enabled',
    ...extra,
  };
}

export function endpoint(id: string, extra: Partial<EndpointOut> = {}): EndpointOut {
  return {
    id,
    provider_id: 'prv_1',
    name: `节点 ${id}`,
    base_url: 'http://10.0.0.8:8000/v1',
    max_concurrency: CONCURRENCY,
    weight: WEIGHT,
    status: 'enabled',
    ...extra,
  };
}

export function provider(id: string, extra: Partial<ProviderOut> = {}): ProviderOut {
  return {
    id,
    preset_key: 'qwen',
    name: `供应商 ${id}`,
    hosting_type: 'domestic_cloud',
    data_residency: 'domestic',
    chat_protocol: 'openai_compat',
    dialect: 'standard',
    auth_type: 'bearer',
    base_url: 'https://qwen.example.com/v1',
    rate_limits: {},
    embed_batch_limit: BATCH,
    status: 'enabled',
    credentials: [],
    endpoints: [],
    ...extra,
  };
}

export function model(id: string, extra: Partial<ModelOut> = {}): ModelOut {
  return {
    id,
    provider_id: 'prv_1',
    category: 'llm',
    model_name: `m-${id}`,
    display_name: `模型 ${id}`,
    tier: 'balanced',
    capabilities: [],
    max_context_tokens: CONTEXT,
    max_output_tokens: OUTPUT,
    ttft_timeout_seconds: TTFT,
    total_timeout_seconds: TOTAL,
    default_params: {},
    pricing: { input_per_1m_cny: 0, output_per_1m_cny: 0, unit_price_cny: 0, unit_scale: 1 },
    rate_limits: {},
    api_options: {},
    status: 'enabled',
    ...extra,
  };
}

export function space(id: number, extra: Partial<EmbeddingSpaceOut> = {}): EmbeddingSpaceOut {
  return {
    id,
    name: `空间 ${id}`,
    model_id: 'emb',
    model_version: 'v1',
    dims: DIMS,
    input_format: 'passage_query',
    vector_type: 'vector',
    ...extra,
  };
}

export function route(alias: string, extra: Partial<ModelRouteOut> = {}): ModelRouteOut {
  return {
    id: `mrt_${alias}`,
    alias,
    category: 'llm',
    primary_model_id: 'm1',
    fallback_model_ids: [],
    max_data_residency: 'domestic',
    status: 'enabled',
    ...extra,
  };
}

/** 打开的弹窗（最后一个） */
export function dialog(): HTMLElement {
  return [...document.querySelectorAll<HTMLElement>('.el-dialog')].at(-1) as HTMLElement;
}

export function inputNamed(name: string, scope: ParentNode = document.body): HTMLInputElement {
  return scope.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
}

/** 下拉按 aria-controls 找到它自己的选项，点选文字为 text 的一项 */
export async function pickOption(select: Element | null | undefined, text: string): Promise<void> {
  const input = select?.querySelector('input');
  const listId = input?.getAttribute('aria-controls');
  const list = listId ? document.getElementById(listId) : null;
  const option = [...(list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item') ?? [])].find(
    (item) => item.textContent?.trim() === text,
  );
  if (!option) {
    throw new Error(`选项不存在：${text}`);
  }
  option.click();
  await flush();
}

/** 下拉里的全部选项文字 */
export function optionTexts(select: Element | null | undefined): string[] {
  const listId = select?.querySelector('input')?.getAttribute('aria-controls');
  const list = listId ? document.getElementById(listId) : null;
  return [...(list?.querySelectorAll('.el-select-dropdown__item') ?? [])].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

/** 当前显示的消息提示 */
export function messageTexts(): string[] {
  return [...document.querySelectorAll('.el-message__content')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

/** 等确认框出现，返回说明文字并点确认 */
export async function acceptConfirm(): Promise<string> {
  const box = await vi.waitFor(() => {
    const found = document.querySelector<HTMLElement>('.el-message-box');
    if (!found) {
      throw new Error('确认框还没出现');
    }
    return found;
  });
  const text = box.querySelector('.el-message-box__message')?.textContent?.trim() ?? '';
  [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();
  return text;
}
