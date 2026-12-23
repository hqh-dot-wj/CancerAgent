import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Component, defineComponent, h } from 'vue';
import type { UsableModelOut, UsableRouteOut } from '@/api/modelHub';
import { provideTargetCatalog } from '@/components/model';
import { flush, mount, typeInto, unmountAll } from '@/testing';
import type { ModelSelection } from '../dsl/types';
import ModelField from './ModelField.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

/** 智能体编辑器里的写法：页面提供使用权目录 */
const Host = defineComponent({
  inheritAttrs: false,
  setup(_, { attrs }) {
    provideTargetCatalog();
    return () => h(ModelField as Component, attrs);
  },
});

function model(
  id: string,
  capabilities: UsableModelOut['capabilities'] = ['text'],
): UsableModelOut {
  return {
    id,
    category: 'llm',
    status: 'enabled',
    display_name: `名${id}`,
    model_name: `m-${id}`,
    capabilities,
    vision_upgrade_model_id: null,
  } as UsableModelOut;
}

function route(alias: string, primary: string): UsableRouteOut {
  return {
    id: alias,
    alias,
    category: 'llm',
    status: 'enabled',
    primary_model_id: primary,
  } as UsableRouteOut;
}

function selection(target: string | null, params: ModelSelection['params'] = {}): ModelSelection {
  return { model_or_route: target, params };
}

function setup(props: Record<string, unknown>) {
  const onApply = vi.fn();
  const mounted = mount(Host, { nodeId: 'agent', onApply, ...props });
  return { ...mounted, onApply };
}

function input(label: string): HTMLInputElement | null {
  return document.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`);
}

async function choose(label: string, option: string): Promise<void> {
  const field = input(label);
  field?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await flush();
  const list = document.getElementById(field?.getAttribute('aria-controls') ?? '');
  const items = [...(list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item') ?? [])];
  items.find((item) => item.textContent?.trim() === option)?.click();
  await flush();
}

function options(label: string): string[] {
  const list = document.getElementById(input(label)?.getAttribute('aria-controls') ?? '');
  return [...(list?.querySelectorAll('.el-select-dropdown__item') ?? [])].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function ops(onApply: ReturnType<typeof vi.fn>): unknown[] {
  return onApply.mock.calls.map(([op]) => op);
}

function isUnusable(): boolean {
  return document.querySelector('.model-field__target')?.classList.contains('is-unusable') ?? false;
}

describe('ModelField', () => {
  beforeEach(() => {
    listUsableModels.mockResolvedValue([model('think', ['text', 'reasoning']), model('plain')]);
    listUsableRoutes.mockResolvedValue([route('@fast', 'plain')]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('sets the model and the sampling params at their DSL paths', async () => {
    const { onApply } = setup({ model: selection(null) });
    await flush();
    await choose('模型', '名plain · m-plain');
    const temperature = input('温度');
    typeInto(temperature!, '0.7');
    temperature?.dispatchEvent(new Event('change', { bubbles: true }));
    await flush();
    expect(ops(onApply)).toEqual([
      { type: 'node.config', nodeId: 'agent', path: ['model', 'model_or_route'], value: 'plain' },
      {
        type: 'node.config',
        nodeId: 'agent',
        path: ['model', 'params', 'temperature'],
        value: 0.7,
      },
    ]);
    expect(temperature?.placeholder).toBe('默认');
  });

  it('shows reasoning effort only for models that can reason', async () => {
    const { props } = setup({ model: selection('plain') });
    await flush();
    expect(input('推理强度')).toBeNull();
    Object.assign(props, { model: selection('think') });
    await flush();
    expect(input('推理强度')).not.toBeNull();
  });

  it('clears reasoning effort when switching to a model without it', async () => {
    const { onApply } = setup({ model: selection('think', { reasoning_effort: 'high' }) });
    await flush();
    await choose('模型', '@fast');
    expect(ops(onApply)).toEqual([
      { type: 'node.config', nodeId: 'agent', path: ['model', 'model_or_route'], value: '@fast' },
      {
        type: 'node.config',
        nodeId: 'agent',
        path: ['model', 'params', 'reasoning_effort'],
        value: null,
      },
    ]);
  });

  it('keeps a model that is not usable, shown as is and marked red', async () => {
    setup({ model: selection('gone') });
    expect(document.querySelector('.model-field__target.is-unusable')).toBeNull();
    await flush();
    expect(document.querySelector('.model-field__target.is-unusable')).not.toBeNull();
    expect(
      document.querySelector('.model-field__target .el-select__placeholder')?.textContent?.trim(),
    ).toBe('gone');
  });

  it('picks fallbacks among the other usable models, keeping unusable ones red', async () => {
    const { onApply } = setup({ model: selection('plain'), fallbacks: ['gone'] });
    await flush();
    expect(options('备用模型')).toEqual(['gone', '@fast', '名think · m-think']);
    expect(document.querySelector('.fallback-model-select.is-unusable')).not.toBeNull();
    await choose('备用模型', '名think · m-think');
    expect(ops(onApply).at(-1)).toEqual({
      type: 'node.config',
      nodeId: 'agent',
      path: ['fallback_models'],
      value: ['gone', 'think'],
    });
  });

  it('lists only models that can both call tools and give JSON when both are needed', async () => {
    listUsableModels.mockResolvedValue([
      model('tools', ['tool_call']),
      model('json', ['json_object']),
      model('loose', ['tool_call', 'json_object']),
      model('strict', ['tool_call', 'json_schema']),
    ]);
    listUsableRoutes.mockResolvedValue([route('@tools', 'tools'), route('@strict', 'strict')]);
    const { props } = setup({ model: selection('strict'), capability: 'tool_call' });
    await flush();
    expect(options('模型')).toEqual([
      '@tools',
      '@strict',
      '名tools · m-tools',
      '名loose · m-loose',
      '名strict · m-strict',
    ]);
    Object.assign(props, { jsonOutput: true });
    await flush();
    expect(options('模型')).toEqual(['@strict', '名loose · m-loose', '名strict · m-strict']);
    expect(isUnusable()).toBe(false);
    Object.assign(props, { model: selection('tools') });
    await flush();
    expect(isUnusable()).toBe(true);
  });

  it('has no fallbacks when not asked', async () => {
    setup({ model: selection(null) });
    await flush();
    expect(input('备用模型')).toBeNull();
  });
});
