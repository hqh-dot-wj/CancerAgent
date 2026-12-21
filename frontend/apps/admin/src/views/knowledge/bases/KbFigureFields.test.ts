import { ElForm } from 'element-plus';
import { defineComponent, h, reactive } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ModelOut } from '@/api/modelHub';
import { flush, mount, typeInto, unmountAll } from '@/testing';
import KbFigureFields from './KbFigureFields.vue';
import type { FigureMode } from './kbForm';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: async () =>
    [
      { id: 'vl', category: 'llm', status: 'enabled', capabilities: ['text', 'vision'] },
      { id: 'txt', category: 'llm', status: 'enabled', capabilities: ['text'] },
    ].map((item) => ({ ...item, display_name: `名${item.id}`, model_name: item.id }) as ModelOut),
  listRoutes: async () => [],
  listEmbeddingSpaces: async () => [],
}));

const HINT = '开启后，文档里的图片会发给外部视觉模型识别，产生费用';

interface State {
  allowExternal: boolean;
  figureMode: FigureMode;
  figureModel: string | null;
  figureMax: number;
  modelError?: string;
}

/** 包一层 ElForm（ElFormItem 放在表单里），v-model 写回 state；返回 state 供改 props、查结果 */
function open(overrides: Partial<State> = {}): State {
  const state = reactive<State>({
    allowExternal: true,
    figureMode: 'off',
    figureModel: null,
    figureMax: 50,
    ...overrides,
  });
  const Host = defineComponent(
    () => () =>
      h(ElForm, null, () =>
        h(KbFigureFields, {
          ...state,
          'onUpdate:figureMode': (value: FigureMode) => {
            state.figureMode = value;
          },
          'onUpdate:figureModel': (value: string | null) => {
            state.figureModel = value;
          },
          'onUpdate:figureMax': (value: number) => {
            state.figureMax = value;
          },
        }),
      ),
  );
  mount(Host, {}, { permissions: ['model.read'] });
  return state;
}

function field(name: string): HTMLInputElement | null {
  return document.querySelector<HTMLInputElement>(`[name="${name}"]`);
}

function toggleFigure(): void {
  field('figure_mode')?.closest<HTMLElement>('.el-switch')?.click();
}

function optionTexts(): string[] {
  return [...document.querySelectorAll('.el-select-dropdown__item')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

describe('KbFigureFields', () => {
  afterEach(unmountAll);

  it('is absent while external parsing is not allowed', async () => {
    open({ allowExternal: false });
    await flush();
    expect(field('figure_mode')).toBeNull();
    expect(document.body.textContent).not.toContain(HINT);
  });

  it('keeps the cost next to the switch and shows the model and count only when on', async () => {
    const state = open();
    await flush();
    expect(document.body.textContent).toContain(HINT);
    expect(document.querySelector('[aria-label="视觉模型"]')).toBeNull();
    expect(field('figure_max_per_document')).toBeNull();

    toggleFigure();
    await flush();
    expect(state.figureMode).toBe('describe');
    const max = field('figure_max_per_document');
    expect(max?.getAttribute('aria-valuemin')).toBe('1');
    expect(max?.getAttribute('aria-valuemax')).toBe('500');
  });

  it('lists only models that can read images, with the default as placeholder', async () => {
    open({ figureMode: 'describe' });
    await flush();
    const select = document.querySelector<HTMLElement>('[aria-label="视觉模型"]');
    expect(select?.closest('.el-select')?.textContent).toContain('默认');
    select?.closest<HTMLElement>('.el-select__wrapper')?.click();
    await flush();
    expect(optionTexts()).toEqual(['名vl · vl']);
  });

  it('turns image understanding off together with external parsing', async () => {
    const state = open({ figureMode: 'describe' });
    await flush();
    state.allowExternal = false;
    await vi.waitFor(() => expect(state.figureMode).toBe('off'));
    expect(field('figure_mode')).toBeNull();
  });

  it('falls back to the default count when the input is cleared', async () => {
    const state = open({ figureMode: 'describe', figureMax: 120 });
    await flush();
    const max = field('figure_max_per_document') as HTMLInputElement;
    typeInto(max, '');
    await flush();
    expect(state.figureMax).toBe(50);
    typeInto(max, '900');
    await flush();
    expect(state.figureMax).toBe(500);
  });

  it('shows a model rejection under the vision model', async () => {
    const state = open({ figureMode: 'describe' });
    await flush();
    state.modelError = '所选模型不能识别图片';
    const item = document.querySelector('[aria-label="视觉模型"]')?.closest('.el-form-item');
    await vi.waitFor(() =>
      expect(item?.querySelector('.el-form-item__error')?.textContent?.trim()).toBe(
        '所选模型不能识别图片',
      ),
    );
  });
});
