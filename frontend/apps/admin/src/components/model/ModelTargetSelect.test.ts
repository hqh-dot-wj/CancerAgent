import { ElForm } from 'element-plus';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h } from 'vue';
import type { ModelOut, ModelRouteOut } from '@/api/modelHub';
import { flush, mount, unmountAll } from '@/testing';
import ModelTargetSelect from './ModelTargetSelect.vue';
import { provideTargetCatalog } from './useTargetCatalog';

const listModels = vi.fn();
const listRoutes = vi.fn();
const listEmbeddingSpaces = vi.fn();
const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: (...args: unknown[]) => listModels(...args),
  listRoutes: (...args: unknown[]) => listRoutes(...args),
  listEmbeddingSpaces: (...args: unknown[]) => listEmbeddingSpaces(...args),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

/**
 * 页面里的两种写法：
 * - usable：智能体编辑器提供使用权目录，下拉从这里取；
 * - formDisabled：只读表单只在 ElForm 上设禁用，下拉自己不传 disabled。
 */
const Host = defineComponent({
  props: { usable: Boolean, formDisabled: Boolean },
  setup(props) {
    if (props.usable) {
      provideTargetCatalog();
    }
    return () => {
      const select = h(ModelTargetSelect, { modelValue: null, category: 'rerank' });
      return props.formDisabled ? h(ElForm, { disabled: true }, () => select) : select;
    };
  },
});

function model(
  id: string,
  category: ModelOut['category'],
  status = 'enabled',
  extra: Partial<ModelOut> = {},
): ModelOut {
  return {
    id,
    category,
    status,
    display_name: `名${id}`,
    model_name: `m-${id}`,
    ...extra,
  } as ModelOut;
}

function route(alias: string, category: ModelRouteOut['category'], primary = ''): ModelRouteOut {
  return {
    id: alias,
    alias,
    category,
    status: 'enabled',
    primary_model_id: primary,
  } as ModelRouteOut;
}

/** 看图的几种情况：自身带 vision、靠视觉升级模型、升级模型停用、只能读文字 */
function visionCatalog(): void {
  const TEXT: ModelOut['capabilities'] = ['text'];
  const VISION: ModelOut['capabilities'] = ['text', 'vision'];
  listModels.mockResolvedValue([
    model('vl', 'llm', 'enabled', { capabilities: VISION }),
    model('up', 'llm', 'enabled', { capabilities: TEXT, vision_upgrade_model_id: 'vl' }),
    model('off-up', 'llm', 'enabled', { capabilities: TEXT, vision_upgrade_model_id: 'vl-off' }),
    model('vl-off', 'llm', 'disabled', { capabilities: VISION }),
    model('txt', 'llm', 'enabled', { capabilities: TEXT }),
  ]);
  listRoutes.mockResolvedValue([
    route('@see', 'llm', 'up'),
    route('@chat', 'llm', 'txt'),
    route('@gone', 'llm', 'missing'),
  ]);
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

  it('lists only targets with the capability, counting the vision upgrade like the backend', async () => {
    visionCatalog();
    mount(
      ModelTargetSelect,
      { modelValue: null, category: 'llm', capability: 'vision' },
      { permissions: ['model.read'] },
    );
    await flush();
    await open();
    expect(optionTexts()).toEqual(['@see', '名vl · m-vl', '名up · m-up']);
  });

  it('does not filter by capability unless asked', async () => {
    visionCatalog();
    mount(
      ModelTargetSelect,
      { modelValue: null, category: 'llm' },
      { permissions: ['model.read'] },
    );
    await flush();
    await open();
    expect(optionTexts()).toHaveLength(7);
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

  it('lists usable targets under a target catalog without model.read', async () => {
    listUsableModels.mockResolvedValue([model('u1', 'rerank'), model('u2', 'rerank', 'disabled')]);
    listUsableRoutes.mockResolvedValue([route('@usable', 'rerank')]);
    mount(Host, { usable: true });
    await flush();
    await open();
    expect(listModels).not.toHaveBeenCalled();
    expect(optionTexts()).toEqual(['@usable', '名u1 · m-u1']);
  });

  it('follows the disabled state of the surrounding form', async () => {
    mount(Host, { formDisabled: true });
    await flush();
    const wrapper = document.querySelector('.el-select__wrapper');
    expect(wrapper?.classList.contains('is-disabled')).toBe(true);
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
