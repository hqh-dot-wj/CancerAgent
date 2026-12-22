import { afterEach, describe, expect, it, vi } from 'vitest';
import { flush, mount, unmountAll } from '@/testing';
import type { AnyNode, Graph, Ref as VarRef } from '../dsl/types';
import VariableSelect from './VariableSelect.vue';

const START: AnyNode = {
  id: 'start',
  type: 'start',
  title: '',
  config: {
    inputs: [
      {
        name: 'city',
        type: 'string',
        label: '',
        description: '',
        required: false,
        default: null,
        options: [],
        max_length: null,
      },
    ],
  },
};
const SEARCH: AnyNode = { id: 'kb_1', type: 'knowledge_retrieval', title: '查手册' };
const END: AnyNode = { id: 'end', type: 'end', title: '', config: { outputs: [] } };

const GRAPH: Graph = {
  dsl_version: 1,
  kind: 'task',
  conversation_variables: [],
  nodes: [START, SEARCH, END],
  edges: [
    { source: 'start', source_handle: 'out', target: 'kb_1' },
    { source: 'kb_1', source_handle: 'out', target: 'end' },
  ],
  layout: {},
};

function setup(modelValue: VarRef | null, extra: Record<string, unknown> = {}) {
  const onUpdate = vi.fn();
  const mounted = mount(VariableSelect, {
    modelValue,
    graph: GRAPH,
    nodeId: 'end',
    placeholder: '取值',
    'onUpdate:modelValue': onUpdate,
    ...extra,
  });
  return { ...mounted, onUpdate };
}

function trigger(root: HTMLElement): HTMLButtonElement | null {
  return root.querySelector<HTMLButtonElement>('.variable-select__trigger');
}

async function open(root: HTMLElement): Promise<HTMLElement[]> {
  const button = trigger(root);
  button?.click();
  await flush();
  const popup = document.getElementById(button?.getAttribute('aria-describedby') ?? '');
  return [...(popup?.querySelectorAll<HTMLElement>('.variable-picker__item') ?? [])];
}

/** 渲染着的变量选择器（含已关上、还没卸载的） */
function pickers(): number {
  return document.querySelectorAll('.variable-picker').length;
}

function names(items: HTMLElement[]): string[] {
  return items.map((item) => item.querySelector('.variable-picker__name')?.textContent ?? '');
}

describe('VariableSelect', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('shows the picked variable by node name, or the placeholder', async () => {
    const { root, props } = setup({ ref: ['kb_1', 'result'] });
    await flush();
    expect(trigger(root)?.textContent?.trim()).toBe('查手册 / result');
    props.modelValue = null;
    await flush();
    expect(trigger(root)?.textContent?.trim()).toBe('取值');
  });

  it('lists only the given types and emits the picked ref', async () => {
    const { root, onUpdate } = setup(null, { types: ['array[object]'] });
    await flush();
    const items = await open(root);
    expect(names(items)).toEqual(['result']);
    items[0]?.click();
    expect(onUpdate).toHaveBeenLastCalledWith({ ref: ['kb_1', 'result'] });
  });

  it('renders the variable list only while open', async () => {
    const { root } = setup(null);
    setup({ ref: ['kb_1', 'result'] });
    await flush();
    expect(pickers()).toBe(0);
    const items = await open(root);
    expect(pickers()).toBe(1);
    items[0]?.click();
    await vi.waitFor(() => {
      expect(pickers()).toBe(0);
    });
  });

  it('marks a ref that is not among the candidates and can clear it', async () => {
    const { root, onUpdate } = setup({ ref: ['gone', 'text'] });
    await flush();
    expect(root.querySelector('.variable-select')?.classList.contains('is-invalid')).toBe(true);
    expect(trigger(root)?.title).toBe('gone.text');
    root.querySelector<HTMLButtonElement>('.variable-select__icon.is-clear')?.click();
    expect(onUpdate).toHaveBeenLastCalledWith(null);
  });

  it('cannot be opened or cleared when disabled', async () => {
    const { root, onUpdate } = setup({ ref: ['kb_1', 'result'] }, { disabled: true });
    await flush();
    expect(trigger(root)?.disabled).toBe(true);
    expect(root.querySelector('.variable-select__icon.is-clear')).toBeNull();
    expect(await open(root)).toEqual([]);
    expect(onUpdate).not.toHaveBeenCalled();
  });
});
