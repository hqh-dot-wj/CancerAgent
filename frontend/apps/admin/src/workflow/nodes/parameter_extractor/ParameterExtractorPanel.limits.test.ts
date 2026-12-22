import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { flush, unmountAll } from '@/testing';
import { chainGraph, mountNode, stubLayout } from '@/workflow/controls/nodeTesting';
import type { AnyNode, NodeOf } from '@/workflow/dsl/types';
import { parameterExtractorSpec } from '.';
import ParameterExtractorPanel from './ParameterExtractorPanel.vue';
import { PARAMETERS_MAX } from './parameters';

// 字段声明换成替身，只看面板给它的限制：满 20 行的真控件太重，上限的行为在 FieldDeclEditor.test.ts 里测
vi.mock('@/workflow/controls/FieldDeclEditor.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'FieldDeclEditorStub',
      props: {
        base: { type: Array, required: true },
        types: { type: Array, required: true },
        reserved: { type: Array, required: true },
        max: { type: Number, required: true },
        min: { type: Number, required: true },
        namePrefix: { type: String, required: true },
      },
      setup(props) {
        return () =>
          h('div', {
            class: 'field-decl-stub',
            'data-base': props.base.join('/'),
            'data-types': props.types.join(','),
            'data-reserved': props.reserved.join(','),
            'data-max': String(props.max),
            'data-min': String(props.min),
            'data-prefix': props.namePrefix,
          });
      },
    }),
  };
});

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };

describe('parameter_extractor panel limits', () => {
  beforeAll(() => {
    stubLayout();
  });

  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('declares parameters with their own types, reserved name, prefix and limits', async () => {
    const config = parameterExtractorSpec.defaultConfig({ kind: 'task' });
    const node: NodeOf<'parameter_extractor'> = {
      id: 'ext_1',
      type: 'parameter_extractor',
      title: '',
      config,
    };
    const graph = chainGraph('task', [START, node]);
    const { root } = mountNode(ParameterExtractorPanel, { graph, node, disabled: false });
    await flush();
    const stub = root.querySelector<HTMLElement>('.field-decl-stub');
    expect({ ...stub?.dataset }).toEqual({
      base: 'parameters',
      types: 'string,number,boolean,array[string],array[number]',
      reserved: 'missing',
      max: String(PARAMETERS_MAX),
      min: '1',
      prefix: 'param',
    });
  });
});
