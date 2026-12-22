import { ElForm } from 'element-plus';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type Component, computed, defineComponent, h, type PropType } from 'vue';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import type { AnyNode, Condition, ConditionItem, Graph, Issue } from '../dsl/types';
import { provideIssueSource } from '../editor/issues';
import ConditionEditor from './ConditionEditor.vue';
import {
  allDisabled,
  chainGraph,
  fieldError,
  fieldOf,
  lastCall,
  pickVariable,
} from './nodeTesting';

/** 条件编辑器放在一张表单里，同面板：ElForm 的 disabled 管只读，问题来源由外面给；其余 props 原样传下去 */
const EDITOR: Component = ConditionEditor;
const Host = defineComponent({
  name: 'ConditionEditorHost',
  inheritAttrs: false,
  props: {
    disabled: { type: Boolean, default: false },
    issues: { type: Array as PropType<readonly Issue[]>, default: () => [] },
  },
  setup(props, { attrs }) {
    provideIssueSource({ issues: computed(() => props.issues) });
    return () => h(ElForm, { disabled: props.disabled }, () => h(EDITOR, attrs));
  },
});

const NODE_ID = 'if_1';
const BASE = ['cases', 0, 'condition'];
const POINTER = '/config/cases/0/condition';

const START: AnyNode = {
  id: 'start',
  type: 'start',
  title: '',
  config: {
    inputs: [
      { name: 'query', label: '问题', type: 'string', required: true, description: '' },
      { name: 'amount', label: '金额', type: 'number', required: true, description: '' },
      { name: 'vip', label: '会员', type: 'boolean', required: true, description: '' },
      { name: 'tags', label: '标签', type: 'array[string]', required: false, description: '' },
    ],
  },
};
const IF_NODE: AnyNode = { id: NODE_ID, type: 'if_else', title: '', config: { cases: [] } };
const GRAPH: Graph = chainGraph('task', [START, IF_NODE]);

function row(left: string | null, op: ConditionItem['op'], right: ConditionItem['right'] = null) {
  return { left: left ? { ref: ['start', left] } : null, op, right } as ConditionItem;
}

function setup(condition: Condition, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const props = { nodeId: NODE_ID, graph: GRAPH, base: BASE, condition, onApply, ...extra };
  return { ...mount(Host, props), onApply };
}

function field(index: number, key: string): HTMLElement | null {
  return fieldOf(NODE_ID, `${POINTER}/items/${index}/${key}`);
}

/** 打开一行的运算符下拉；返回各项的文字和元素 */
async function openOperators(index: number): Promise<HTMLElement[]> {
  const input = field(index, 'op')?.querySelector('input');
  field(index, 'op')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await flush();
  const list = document.getElementById(input?.getAttribute('aria-controls') ?? '');
  return [...(list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item') ?? [])];
}

async function chooseOperator(index: number, label: string): Promise<void> {
  const items = await openOperators(index);
  items.find((item) => item.textContent?.trim() === label)?.click();
  await flush();
}

/** 点格子里的 {x}，在弹出的变量选择器里列出变量名；给了 name 就选它 */
async function pickFromToggle(cell: HTMLElement | null, name?: string): Promise<string[]> {
  const toggle = cell?.querySelector<HTMLElement>('button[aria-label="使用变量"]');
  toggle?.click();
  await flush();
  // 弹出层挂在 body 上，按触发按钮上的 aria-describedby 找
  const popper = document.getElementById(toggle?.getAttribute('aria-describedby') ?? '');
  const items = [...(popper?.querySelectorAll<HTMLElement>('.variable-picker__item') ?? [])];
  const nameOf = (item: HTMLElement) => item.querySelector('.variable-picker__name')?.textContent;
  items.find((item) => name !== undefined && nameOf(item) === name)?.click();
  await flush();
  return items.map((item) => nameOf(item) ?? '');
}

function configOp(path: readonly (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: NODE_ID, path: [...BASE, ...path], value };
}

describe('ConditionEditor', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('offers only the operators of the left type', async () => {
    setup({ logic: 'and', items: [row('amount', 'gt', { value: 3 })] });
    await flush();
    const labels = (await openOperators(0)).map((item) => item.textContent?.trim());
    expect(labels).toEqual([
      '等于',
      '不等于',
      '大于',
      '大于等于',
      '小于',
      '小于等于',
      '为空',
      '不为空',
    ]);
  });

  it('picking the left emits the whole row with the first operator of its type', async () => {
    const { onApply } = setup({ logic: 'and', items: [row(null, null)] });
    await flush();
    expect(field(0, 'op')?.querySelector('input')?.disabled).toBe(true);
    await pickVariable(NODE_ID, `${POINTER}/items/0/left`, 'vip');
    expect(lastCall(onApply)).toEqual(
      configOp(['items', 0], { left: { ref: ['start', 'vip'] }, op: 'is_true', right: null }),
    );
  });

  it('a new left of another type clears an operator and right side that no longer fit', async () => {
    const { onApply } = setup({
      logic: 'and',
      items: [row('query', 'starts_with', { value: 'a' })],
    });
    await flush();
    await pickVariable(NODE_ID, `${POINTER}/items/0/left`, 'amount');
    expect(lastCall(onApply)).toEqual(configOp(['items', 0], row('amount', 'eq')));
  });

  it('clearing the left empties the row', async () => {
    const { onApply } = setup({ logic: 'and', items: [row('query', 'eq', { value: 'a' })] });
    await flush();
    field(0, 'left')?.querySelector<HTMLButtonElement>('.variable-select__icon.is-clear')?.click();
    expect(lastCall(onApply)).toEqual(configOp(['items', 0], row(null, null)));
  });

  it('changing the operator keeps a right side of the same type and clears one of another', async () => {
    const { onApply } = setup({ logic: 'and', items: [row('query', 'eq', { value: 'a' })] });
    await flush();
    await chooseOperator(0, '包含');
    expect(lastCall(onApply)).toEqual(
      configOp(['items', 0], row('query', 'contains', { value: 'a' })),
    );
    await chooseOperator(0, '属于');
    expect(lastCall(onApply)).toEqual(configOp(['items', 0], row('query', 'in')));
  });

  it('operators without a right side hide it', async () => {
    setup({ logic: 'and', items: [row('query', 'empty'), row('vip', 'is_true')] });
    await flush();
    expect(field(0, 'right')).toBeNull();
    expect(field(1, 'right')).toBeNull();
    expect(field(0, 'op')).not.toBeNull();
  });

  it('the right input follows the type the operator expects', async () => {
    setup({
      logic: 'and',
      items: [row('amount', 'gt'), row('query', 'in'), row('tags', 'contains'), row('query', 'eq')],
    });
    await flush();
    expect(field(0, 'right')?.querySelector('.el-input-number')).not.toBeNull();
    expect(field(1, 'right')?.querySelector('.el-select')).not.toBeNull();
    expect(field(2, 'right')?.querySelector('input.el-input__inner')).not.toBeNull();
    expect(field(3, 'right')?.querySelector('input.el-input__inner')).not.toBeNull();
  });

  it('typing a constant emits only the right cell', async () => {
    const { onApply } = setup({ logic: 'and', items: [row('query', 'eq')] });
    await flush();
    typeInto(field(0, 'right')!.querySelector('input')!, '退款');
    expect(lastCall(onApply)).toEqual(configOp(['items', 0, 'right'], { value: '退款' }));
  });

  it('the right side switches to a variable of the expected type and back', async () => {
    const { onApply, props } = setup({ logic: 'and', items: [row('query', 'eq')] });
    await flush();
    const names = await pickFromToggle(field(0, 'right'), 'user_name');
    expect(names).toContain('query');
    expect(names).not.toContain('amount');
    expect(lastCall(onApply)).toEqual(
      configOp(['items', 0, 'right'], { ref: ['sys', 'user_name'] }),
    );

    props.condition = { logic: 'and', items: [row('query', 'eq', { ref: ['sys', 'user_name'] })] };
    await flush();
    expect(field(0, 'right')?.querySelector('.variable-select__value')?.textContent).toBe(
      '系统 / user_name',
    );
    field(0, 'right')?.querySelector<HTMLElement>('button[aria-label="使用常量"]')?.click();
    expect(lastCall(onApply)).toEqual(configOp(['items', 0, 'right'], null));
  });

  it('adds and removes rows; one row cannot be removed', async () => {
    const one = { logic: 'and' as const, items: [row('query', 'eq')] };
    const { root, onApply, props } = setup(one);
    await flush();
    const removeButtons = () => [
      ...root.querySelectorAll<HTMLButtonElement>('button[aria-label="删除条件"]'),
    ];
    expect(removeButtons()[0]?.disabled).toBe(true);
    findByText('添加条件', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual(configOp(['items'], [row('query', 'eq'), row(null, null)]));

    props.condition = { logic: 'and', items: [row('query', 'eq'), row('vip', 'is_true')] };
    await flush();
    removeButtons()[0]?.click();
    expect(lastCall(onApply)).toEqual(configOp(['items'], [row('vip', 'is_true')]));
  });

  it('shows the and / or switch only with several rows and toggles the whole group', async () => {
    const { root, onApply, props } = setup({ logic: 'and', items: [row('query', 'eq')] });
    await flush();
    expect(findByText('且', 'button', root)).toBeUndefined();
    props.condition = { logic: 'and', items: [row('query', 'eq'), row('vip', 'is_true')] };
    await flush();
    findByText('且', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual(configOp(['logic'], 'or'));
    props.condition = { logic: 'or', items: [row('query', 'eq'), row('vip', 'is_true')] };
    await flush();
    findByText('或', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual(configOp(['logic'], 'and'));
  });

  it('shows issues under the cells they point at', async () => {
    const paths = [`${POINTER}/items/0/left`, `${POINTER}/items/1/op`, `${POINTER}/items/1/right`];
    const issues: Issue[] = [
      ...paths.map((path): Issue => ({
        code: 'FIELD_REQUIRED',
        level: 'error',
        message: 'x',
        node_id: NODE_ID,
        path,
      })),
      {
        code: 'FIELD_REQUIRED',
        level: 'error',
        message: 'x',
        node_id: NODE_ID,
        path: `${POINTER}/items`,
      },
    ];
    setup({ logic: 'and', items: [row(null, null), row('query', 'eq')] }, { issues });
    await vi.waitFor(() => {
      expect([...paths, `${POINTER}/items`].map((path) => fieldError(NODE_ID, path))).toEqual([
        '必填项未填写',
        '必填项未填写',
        '必填项未填写',
        '必填项未填写',
      ]);
    });
  });

  it('is read-only inside a disabled form', async () => {
    const condition: Condition = {
      logic: 'and',
      items: [row('query', 'eq', { value: 'a' }), row('vip', 'is_true')],
    };
    const { root, onApply } = setup(condition, { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    expect(root.querySelector('button[aria-label="使用变量"]')).toBeNull();
    expect(root.querySelector('.variable-select__icon.is-clear')).toBeNull();
    findByText('添加条件', 'button', root)?.click();
    findByText('且', 'button', root)?.click();
    expect(onApply).not.toHaveBeenCalled();
  });
});
