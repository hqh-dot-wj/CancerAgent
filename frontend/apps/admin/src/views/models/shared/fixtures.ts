/**
 * 模型中心各页测试共用的数据与操作（只给 *.test.ts 用）。
 */
import { ProblemDetailError } from '@agent-platform/api-client';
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
  ReferenceKind,
  ReferenceOut,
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
const BAD_REQUEST = 400;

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
    default_rate_limits: {},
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
    consecutive_failures: 0,
    last_error: null,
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
    last_latency_ms: null,
    last_checked_at: null,
    last_error: null,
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
    custom_header_names: [],
    ...extra,
  };
}

/** provider_name 默认按 provider_id 取「供应商 <id>」，同 provider() 的默认名称 */
export function model(id: string, extra: Partial<ModelOut> = {}): ModelOut {
  return {
    id,
    provider_id: 'prv_1',
    provider_name: `供应商 ${extra.provider_id ?? 'prv_1'}`,
    updated_at: null,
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
    description: null,
    updated_at: null,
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

/** 打开的抽屉（最后一个） */
export function drawer(): HTMLElement {
  return [...document.querySelectorAll<HTMLElement>('.el-drawer')].at(-1) as HTMLElement;
}

/** 后端返回的 problem+json 错误 */
export function problem(code: string, status: number = BAD_REQUEST): ProblemDetailError {
  return new ProblemDetailError({ type: 'about:blank', title: code, status, code });
}

/** 表单项（.el-form-item）的标题，按顺序 */
export function formLabels(scope: ParentNode): string[] {
  return [...scope.querySelectorAll('.el-form-item__label')].map(
    (label) => label.textContent?.trim() ?? '',
  );
}

/** 标题为 label 的表单项 */
export function formItem(scope: ParentNode, label: string): HTMLElement | undefined {
  return [...scope.querySelectorAll<HTMLElement>('.el-form-item')].find(
    (item) => item.querySelector('.el-form-item__label')?.textContent?.trim() === label,
  );
}

/** 展开弹窗里标题为 title 的折叠面板（已展开时不动） */
export async function expand(scope: ParentNode, title: string): Promise<void> {
  const header = [...scope.querySelectorAll<HTMLElement>('.el-collapse-item__header')].find(
    (item) => item.textContent?.trim() === title,
  );
  if (!header) {
    throw new Error(`折叠面板不存在：${title}`);
  }
  if (!header.classList.contains('is-active')) {
    header.click();
    await flush();
  }
}

/** 给数字框填值：ElInputNumber 在 change 时提交 */
export async function typeNumber(input: HTMLInputElement, value: string): Promise<void> {
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('change', { bubbles: true }));
  await flush();
}

/** 一处引用 */
export function reference(
  kind: ReferenceKind,
  id: string,
  extra: Partial<ReferenceOut> = {},
): ReferenceOut {
  return { kind, id, label: `${kind} ${id}`, field: 'space_id', target: 'm1', ...extra };
}

/** 等停用、删除的确认框（ActionConfirmDialog）出现并拉完引用 */
export async function confirmBox(): Promise<HTMLElement> {
  return vi.waitFor(() => {
    const box = [...document.querySelectorAll<HTMLElement>('.action-confirm')].at(-1);
    if (!box?.querySelector('.action-confirm__message, .empty-state')) {
      throw new Error('确认框还没准备好');
    }
    return box;
  });
}

export function confirmMessage(box: HTMLElement): string {
  return box.querySelector('.action-confirm__message')?.textContent?.trim() ?? '';
}

/** 列出的引用：每行「类别 名称 字段」 */
export function referenceRows(scope: ParentNode): string[] {
  return [...scope.querySelectorAll('.reference-list__item')].map((item) =>
    [...item.children].map((part) => part.textContent?.trim() ?? '').join(' '),
  );
}

/** 确认框里列出的引用 */
export function confirmReferences(box: HTMLElement): string[] {
  return referenceRows(box);
}

/** 确认框的确认按钮；有引用不能删时没有 */
export function confirmOk(box: HTMLElement): HTMLButtonElement | null {
  return box.querySelector<HTMLButtonElement>('.action-confirm__ok');
}

/** 行内文字为 text 的按钮 */
export function rowButton(row: Element | undefined, text: string): HTMLButtonElement | undefined {
  return [...(row?.querySelectorAll<HTMLButtonElement>('button') ?? [])].find(
    (button) => button.textContent?.trim() === text,
  );
}
