import { ElForm } from 'element-plus';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type Component, defineComponent, h } from 'vue';
import { flush, mount, typeInto, unmountAll } from '@/testing';
import type { AnyNode, Graph, ValueOrRef, VarType } from '../dsl/types';
import { allDisabled, chainGraph, lastCall } from './nodeTesting';
import { constantType, refTypes } from './valueOrRef';
import ValueOrRefInput from './ValueOrRefInput.vue';

/** 取值输入放在一张表单里：ElForm 的 disabled 管只读；其余 props 原样传下去 */
const INPUT: Component = ValueOrRefInput;
const Host = defineComponent({
  name: 'ValueOrRefInputHost',
  inheritAttrs: false,
  props: { disabled: { type: Boolean, default: false } },
  setup(props, { attrs }) {
    return () => h(ElForm, { disabled: props.disabled }, () => h(INPUT, attrs));
  },
});

const START: AnyNode = {
  id: 'start',
  type: 'start',
  title: '',
  config: {
    inputs: [
      { name: 'amount', label: '金额', type: 'number', required: true, description: '' },
      { name: 'profile', label: '资料', type: 'object', required: false, description: '' },
    ],
  },
};
const ASSIGN: AnyNode = {
  id: 'var_1',
  type: 'variable_assigner',
  title: '',
  config: { items: [] },
};
const GRAPH: Graph = chainGraph('task', [START, ASSIGN]);

interface SetupProps {
  type: VarType | null;
  modelValue: ValueOrRef | null;
  disabled?: boolean;
}

function setup(props: SetupProps) {
  const onUpdate = vi.fn();
  const mounted = mount(Host, {
    graph: GRAPH,
    nodeId: 'var_1',
    ariaLabel: '值',
    'onUpdate:modelValue': onUpdate,
    ...props,
  });
  return { ...mounted, onUpdate };
}

function toggle(root: HTMLElement, label: '使用变量' | '使用常量'): HTMLElement | null {
  return root.querySelector<HTMLElement>(`button[aria-label="${label}"]`);
}

/** 点 {x}，在弹出的变量选择器里列出变量名；给了 name 就选它 */
async function pickFromToggle(root: HTMLElement, name?: string): Promise<string[]> {
  const button = toggle(root, '使用变量');
  button?.click();
  await flush();
  // 弹出层挂在 body 上，按触发按钮上的 aria-describedby 找
  const popper = document.getElementById(button?.getAttribute('aria-describedby') ?? '');
  const items = [...(popper?.querySelectorAll<HTMLElement>('.variable-picker__item') ?? [])];
  const nameOf = (item: HTMLElement) => item.querySelector('.variable-picker__name')?.textContent;
  items.find((item) => name !== undefined && nameOf(item) === name)?.click();
  await flush();
  return items.map((item) => nameOf(item) ?? '');
}

describe('valueOrRef rules', () => {
  it('edits constants of the field-default types and infers the type from the value', () => {
    expect(constantType('number', null)).toBe('number');
    expect(constantType('array[string]', null)).toBe('array[string]');
    expect(constantType('object', null)).toBeNull();
    expect(constantType('array[number]', null)).toBeNull();
    expect(constantType(null, undefined)).toBe('string');
    expect(constantType(null, true)).toBe('boolean');
    expect(constantType(null, ['a'])).toBe('array[string]');
    expect(constantType(null, { a: 1 })).toBeNull();
    expect(refTypes('number')).toEqual(['number']);
    expect(refTypes(null)).toBeUndefined();
  });
});

describe('ValueOrRefInput', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('types a text constant and clears it to null', async () => {
    const { root, onUpdate, props } = setup({ type: 'string', modelValue: null });
    await flush();
    const input = root.querySelector<HTMLInputElement>('input[aria-label="值"]')!;
    typeInto(input, '退款');
    expect(lastCall(onUpdate)).toEqual({ value: '退款' });
    props.modelValue = { value: '退款' };
    await flush();
    typeInto(input, '');
    expect(lastCall(onUpdate)).toBeNull();
  });

  it('gives a number box for numbers and a multi-select for text lists', async () => {
    const { root, props } = setup({ type: 'number', modelValue: { value: 3 } });
    await flush();
    expect(root.querySelector('.el-input-number')).not.toBeNull();
    props.type = 'array[string]';
    props.modelValue = { value: ['a', 'b'] };
    await flush();
    expect(root.querySelector('.el-select')).not.toBeNull();
    expect(root.querySelector('.el-input-number')).toBeNull();
  });

  it('switches a constant to a variable of the same type', async () => {
    const { root, onUpdate } = setup({ type: 'number', modelValue: { value: 3 } });
    await flush();
    const names = await pickFromToggle(root, 'amount');
    expect(names).toEqual(['amount']);
    expect(lastCall(onUpdate)).toEqual({ ref: ['start', 'amount'] });
  });

  it('shows a variable by node name and switches back to an empty constant', async () => {
    const { root, onUpdate } = setup({ type: 'number', modelValue: { ref: ['start', 'amount'] } });
    await flush();
    expect(root.querySelector('.variable-select__value')?.textContent).toBe('开始 / amount');
    expect(root.querySelector('.el-input-number')).toBeNull();
    toggle(root, '使用常量')?.click();
    expect(lastCall(onUpdate)).toBeNull();
  });

  it('types without a constant control only take variables', async () => {
    const { root } = setup({ type: 'object', modelValue: null });
    await flush();
    expect(root.querySelector('.variable-select')).not.toBeNull();
    expect(toggle(root, '使用变量')).toBeNull();
    expect(toggle(root, '使用常量')).toBeNull();
  });

  it('an unknown type keeps the constant editable and lists every variable', async () => {
    const { root } = setup({ type: null, modelValue: { value: true } });
    await flush();
    expect(root.querySelector('.el-select')).not.toBeNull();
    const names = await pickFromToggle(root);
    expect(names).toEqual(expect.arrayContaining(['amount', 'profile', 'user_id']));
  });

  it('is read-only inside a disabled form', async () => {
    const { root, onUpdate, props } = setup({
      type: 'string',
      modelValue: { value: 'a' },
      disabled: true,
    });
    await flush();
    expect(allDisabled(root)).toBe(true);
    expect(toggle(root, '使用变量')).toBeNull();
    props.modelValue = { ref: ['start', 'amount'] };
    props.type = 'number';
    await flush();
    expect(allDisabled(root)).toBe(true);
    expect(toggle(root, '使用常量')).toBeNull();
    expect(onUpdate).not.toHaveBeenCalled();
  });
});
