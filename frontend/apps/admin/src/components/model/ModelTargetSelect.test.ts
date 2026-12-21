import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ModelOut, ModelRouteOut } from '@/api/modelHub';
import { flush, mount, unmountAll } from '@/testing';
import ModelTargetSelect from './ModelTargetSelect.vue';

const listModels = vi.fn();
const listRoutes = vi.fn();
const listEmbeddingSpaces = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: (...args: unknown[]) => listModels(...args),
  listRoutes: (...args: unknown[]) => listRoutes(...args),
  listEmbeddingSpaces: (...args: unknown[]) => listEmbeddingSpaces(...args),
}));

function model(id: string, category: ModelOut['category'], status = 'enabled'): ModelOut {
  return { id, category, status, display_name: `名${id}`, model_name: `m-${id}` } as ModelOut;
}

function route(alias: string, category: ModelRouteOut['category']): ModelRouteOut {
  return { id: alias, alias, category, status: 'enabled' } as ModelRouteOut;
}

function optionTexts(): string[] {
  return [...document.querySelectorAll('.el-select-dropdown__item')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function groupTitles(): string[] {
  return [...document.querySelectorAll('.el-select-group__title')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function shownValue(): string {
  return (
    document.querySelector('.el-select__placeholder:not(.is-transparent)')?.textContent?.trim() ??
    ''
  );
}

async function open(): Promise<void> {
  document.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await flush();
}

describe('ModelTargetSelect', () => {
  beforeEach(() => {
    listModels.mockResolvedValue([
      model('r1', 'rerank'),
      model('r2', 'rerank', 'disabled'),
      model('e1', 'embedding'),
    ]);
    listRoutes.mockResolvedValue([route('@rerank', 'rerank'), route('@ocr', 'ocr_doc')]);
    listEmbeddingSpaces.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('lists enabled routes first, then enabled models of the same category', async () => {
    mount(
      ModelTargetSelect,
      { modelValue: null, category: 'rerank' },
      { permissions: ['model.read'] },
    );
    await flush();
    await open();
    expect(groupTitles()).toEqual(['路由', '模型']);
    expect(optionTexts()).toEqual(['@rerank', '名r1 · m-r1']);
  });

  it('shows a value that is no longer in the catalog as it is', async () => {
    mount(
      ModelTargetSelect,
      { modelValue: 'gone-model', category: 'rerank' },
      { permissions: ['model.read'] },
    );
    await flush();
    expect(shownValue()).toBe('gone-model');
  });

  it('does not load the catalog without model.read, but still shows the current value', async () => {
    mount(ModelTargetSelect, { modelValue: '@rerank', category: 'rerank' });
    await flush();
    expect(listModels).not.toHaveBeenCalled();
    expect(shownValue()).toBe('@rerank');
  });

  it('selects a model by id and a route by alias', async () => {
    const onUpdate = vi.fn();
    mount(
      ModelTargetSelect,
      { modelValue: null, category: 'rerank', 'onUpdate:modelValue': onUpdate },
      { permissions: ['model.read'] },
    );
    await flush();
    await open();
    const items = [...document.querySelectorAll<HTMLElement>('.el-select-dropdown__item')];
    items.find((item) => item.textContent?.includes('m-r1'))?.click();
    items.find((item) => item.textContent?.includes('@rerank'))?.click();
    await flush();
    expect(onUpdate.mock.calls.map(([value]) => value)).toEqual(['r1', '@rerank']);
  });
});
