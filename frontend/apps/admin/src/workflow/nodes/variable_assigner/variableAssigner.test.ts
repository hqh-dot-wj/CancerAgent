import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import {
  allDisabled,
  chainGraph,
  changeNumber,
  fieldError,
  fieldOf,
  lastCall,
  mountNode,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, ConversationVariable, Graph, Issue, NodeOf } from '@/workflow/dsl/types';
import type { Assignment } from './assignments';
import VariableAssignerCard from './VariableAssignerCard.vue';
import VariableAssignerPanel from './VariableAssignerPanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

const NODE_ID = 'var_1';
const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
const VARIABLES: ConversationVariable[] = [
  { name: 'tags', type: 'array[string]', default: null },
  { name: 'count', type: 'number', default: null },
  { name: 'note', type: 'string', default: null },
];

function assigner(items: Assignment[]): NodeOf<'variable_assigner'> {
  return { id: NODE_ID, type: 'variable_assigner', title: '', config: { items } };
}

function graphOf(node: AnyNode, variables = VARIABLES): Graph {
  return { ...chainGraph('chat', [START, node]), conversation_variables: variables };
}

function setupPanel(
  node: NodeOf<'variable_assigner'>,
  extra: Record<string, unknown> = {},
  variables = VARIABLES,
) {
  const onApply = vi.fn();
  const graph = graphOf(node, variables);
  const mounted = mountNode(VariableAssignerPanel, {
    graph,
    node,
    disabled: false,
    onApply,
    ...extra,
  });
  return { ...mounted, onApply };
}

function cell(index: number, key: keyof Assignment): HTMLElement | null {
  return fieldOf(NODE_ID, `/config/items/${index}/${key}`);
}

/** 打开一格里的下拉，返回各项；给了 option 就点它 */
async function selectIn(target: HTMLElement | null, option?: string): Promise<string[]> {
  const input = target?.querySelector('input');
  target?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await flush();
  const list = document.getElementById(input?.getAttribute('aria-controls') ?? '');
  const items = [...(list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item') ?? [])];
  items.find((item) => option !== undefined && item.textContent?.includes(option))?.click();
  await flush();
  return items.map((item) => item.textContent?.trim() ?? '');
}

function configOp(path: readonly (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: NODE_ID, path, value };
}

const SET_COUNT: Assignment = { variable: 'count', op: 'set', value: { value: 1 } };
const APPEND_TAG: Assignment = { variable: 'tags', op: 'append', value: { value: 'vip' } };

describe('variable_assigner node', () => {
  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('card lists each written variable once', async () => {
    const node = assigner([SET_COUNT, APPEND_TAG, { ...SET_COUNT }, { variable: null, op: 'set' }]);
    const { root } = mountNode(VariableAssignerCard, { node, kind: 'chat' });
    await flush();
    const tags = [...root.querySelectorAll('.summary-tags__tag')].map((tag) => tag.textContent);
    expect(tags.map((tag) => tag?.trim())).toEqual(['count', 'tags']);
  });

  it('picking a variable replaces the row, dropping a value of another type', async () => {
    const { onApply } = setupPanel(assigner([SET_COUNT]));
    await flush();
    const options = await selectIn(cell(0, 'variable'), 'note');
    expect(options).toEqual(['tags文本列表', 'count数字', 'note文本']);
    expect(lastCall(onApply)).toEqual(
      configOp(['items', 0], { variable: 'note', op: 'set', value: null }),
    );
  });

  it('offers append only for arrays; clear drops the value and hides it', async () => {
    const { onApply, props } = setupPanel(assigner([SET_COUNT]));
    await flush();
    expect(await selectIn(cell(0, 'op'))).toEqual(['设为', '清空']);
    props.node = assigner([{ variable: 'tags', op: 'set', value: { value: ['a'] } }]);
    await flush();
    expect(await selectIn(cell(0, 'op'), '追加')).toEqual(['设为', '追加', '清空']);
    expect(lastCall(onApply)).toEqual(
      configOp(['items', 0], { variable: 'tags', op: 'append', value: null }),
    );
    props.node = assigner([{ variable: 'tags', op: 'clear', value: null }]);
    await flush();
    expect(cell(0, 'value')).toBeNull();
  });

  it('edits the value cell by the type the operation expects', async () => {
    const { root, onApply, props } = setupPanel(assigner([SET_COUNT]));
    await flush();
    changeNumber('值', '5');
    expect(lastCall(onApply)).toEqual(configOp(['items', 0, 'value'], { value: 5 }));
    props.node = assigner([APPEND_TAG]);
    await flush();
    typeInto(root.querySelector<HTMLInputElement>('input[aria-label="值"]')!, 'new');
    expect(lastCall(onApply)).toEqual(configOp(['items', 0, 'value'], { value: 'new' }));
  });

  it('adds and removes rows as whole-list changes; the last row stays', async () => {
    const { root, onApply, props } = setupPanel(assigner([SET_COUNT]));
    await flush();
    const remove = () => [
      ...root.querySelectorAll<HTMLButtonElement>('button[aria-label="删除赋值"]'),
    ];
    expect(remove()[0]?.disabled).toBe(true);
    findByText('添加赋值', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual(
      configOp(['items'], [SET_COUNT, { variable: null, op: 'set', value: null }]),
    );
    props.node = assigner([SET_COUNT, APPEND_TAG]);
    await flush();
    remove()[0]?.click();
    expect(lastCall(onApply)).toEqual(configOp(['items'], [APPEND_TAG]));
  });

  it('says so when there are no rows or no conversation variables', async () => {
    setupPanel(assigner([{ variable: null, op: 'set', value: null }]), {}, []);
    await flush();
    cell(0, 'variable')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
    await flush();
    expect(document.body.textContent).toContain('暂无会话变量');
    unmountAll();
    const empty = setupPanel(assigner([]));
    await flush();
    expect(findByText('暂无赋值', 'p', empty.root)).not.toBeUndefined();
  });

  it('panel shows issues under their fields', async () => {
    const paths = [
      '/config/items',
      '/config/items/0/variable',
      '/config/items/0/op',
      '/config/items/0/value',
    ];
    const issue = (path: string): Issue => ({
      code: 'FIELD_REQUIRED',
      level: 'error',
      message: 'x',
      node_id: NODE_ID,
      path,
    });
    setupPanel(assigner([SET_COUNT]), { issues: paths.map(issue) });
    await vi.waitFor(() => {
      expect(paths.map((path) => fieldError(NODE_ID, path))).toEqual(
        paths.map(() => '必填项未填写'),
      );
    });
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const { root, onApply } = setupPanel(assigner([SET_COUNT, APPEND_TAG]), { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    expect(root.querySelector('button[aria-label="使用变量"]')).toBeNull();
    findByText('添加赋值', 'button', root)?.click();
    expect(onApply).not.toHaveBeenCalled();
  });
});
