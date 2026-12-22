import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import openapiText from '../../../../../../../docs/api/openapi.json?raw';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import {
  allDisabled,
  chainGraph,
  changeNumber,
  fieldError,
  fieldOf,
  lastCall,
  mountNode,
  stubLayout,
  typeTemplate,
} from '@/workflow/controls/nodeTesting';
import type { AgentKind, AnyNode, Graph, Issue, NodeOf } from '@/workflow/dsl/types';
import { questionClassifierSpec } from '.';
import {
  CLASS_DESCRIPTION_MAX_LENGTH,
  CLASS_NAME_MAX_LENGTH,
  CLASSES_MAX,
  type QuestionClass,
} from './classes';
import QuestionClassifierCard from './QuestionClassifierCard.vue';
import QuestionClassifierPanel from './QuestionClassifierPanel.vue';

vi.mock('@/workflow/canvas/OutletRow.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'OutletRowStub',
      props: { outletId: { type: String, required: true } },
      setup(props, { slots }) {
        return () =>
          h('div', { class: 'outlet-row', 'data-outlet': props.outletId }, slots.default?.());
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

interface SchemaProps {
  properties: Record<string, { maxItems?: number; maxLength?: number; maximum?: number }>;
}
const schemas = (
  JSON.parse(openapiText) as { components: { schemas: Record<string, SchemaProps> } }
).components.schemas;

const NODE_ID = 'cls_1';
const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };

const REFUND: QuestionClass = { id: 'class_1', name: '退款', description: '要退钱' };
const INVOICE: QuestionClass = { id: 'class_2', name: '开票', description: '' };

function classifier(classes: QuestionClass[]): NodeOf<'question_classifier'> {
  const config = questionClassifierSpec.defaultConfig({ kind: 'chat' });
  return { id: NODE_ID, type: 'question_classifier', title: '', config: { ...config, classes } };
}

function graphOf(node: AnyNode, kind: AgentKind, handles: string[] = []): Graph {
  const graph = chainGraph(kind, [START, node]);
  const edges = handles.map((handle) => ({ source: NODE_ID, source_handle: handle, target: 'x' }));
  return { ...graph, edges: [...(graph.edges ?? []), ...edges] };
}

function setupPanel(
  node: NodeOf<'question_classifier'>,
  extra: Record<string, unknown> = {},
  kind: AgentKind = 'chat',
  handles: string[] = [],
) {
  const onApply = vi.fn();
  const graph = graphOf(node, kind, handles);
  const mounted = mountNode(QuestionClassifierPanel, {
    graph,
    node,
    disabled: false,
    onApply,
    ...extra,
  });
  return { ...mounted, onApply };
}

function buttons(root: HTMLElement, label: string): HTMLButtonElement[] {
  return [...root.querySelectorAll<HTMLButtonElement>(`button[aria-label="${label}"]`)];
}

function handles(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('[aria-label="拖动排序"]')];
}

function rows(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.class-list__row')];
}

function configOp(path: readonly (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: NODE_ID, path, value };
}

describe('question_classifier node', () => {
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

  it('bounds match the DSL schema', () => {
    expect(CLASSES_MAX).toBe(schemas.QuestionClassifierConfig?.properties.classes?.maxItems);
    expect(CLASS_NAME_MAX_LENGTH).toBe(schemas.QuestionClass?.properties.name?.maxLength);
    expect(CLASS_DESCRIPTION_MAX_LENGTH).toBe(
      schemas.QuestionClass?.properties.description?.maxLength,
    );
  });

  it('outlets are the class ids, labelled by name when there is one', () => {
    const config = classifier([REFUND, { id: 'class_3', name: '', description: '' }]).config!;
    expect(questionClassifierSpec.outlets(config)).toEqual([
      { id: 'class_1', label: '退款' },
      { id: 'class_3' },
    ]);
  });

  it('card has one outlet row per class with its name', async () => {
    const node = classifier([REFUND, { id: 'class_3', name: '', description: '' }, INVOICE]);
    const { root } = mountNode(QuestionClassifierCard, { node, kind: 'chat' });
    await flush();
    const outlets = [...root.querySelectorAll<HTMLElement>('.outlet-row')];
    expect(outlets.map((row) => row.dataset.outlet)).toEqual(['class_1', 'class_3', 'class_2']);
    expect(outlets.map((row) => row.textContent?.trim())).toEqual(['退款', '', '开票']);
  });

  it('panel edits the query, the instruction and the history turns by path', async () => {
    const { onApply } = setupPanel(classifier([REFUND, INVOICE]));
    await flush();
    typeTemplate(NODE_ID, '/config/query', '问');
    expect(lastCall(onApply)).toEqual(configOp(['query'], '问'));
    typeTemplate(NODE_ID, '/config/instruction', '只看');
    expect(lastCall(onApply)).toEqual(configOp(['instruction'], '只看'));
    changeNumber('带上最近几轮', '3');
    expect(lastCall(onApply)).toEqual(configOp(['history_turns'], 3));
    expect(fieldOf(NODE_ID, '/config/model/model_or_route')).not.toBeNull();
  });

  it('task agents have no history turns', async () => {
    setupPanel(classifier([REFUND, INVOICE]), {}, 'task');
    await flush();
    expect(fieldOf(NODE_ID, '/config/history_turns')).toBeNull();
  });

  it('panel edits a class name and description cell by cell', async () => {
    const { root, onApply } = setupPanel(classifier([REFUND, INVOICE]));
    await flush();
    typeInto(root.querySelectorAll<HTMLInputElement>('input[aria-label="名称"]')[1]!, '发票');
    expect(lastCall(onApply)).toEqual(configOp(['classes', 1, 'name'], '发票'));
    typeInto(root.querySelectorAll<HTMLTextAreaElement>('textarea[aria-label="描述"]')[0]!, '退');
    expect(lastCall(onApply)).toEqual(configOp(['classes', 0, 'description'], '退'));
  });

  it('panel adds a class whose id the node has never used', async () => {
    const { root, onApply } = setupPanel(classifier([REFUND, INVOICE]), {}, 'chat', ['class_6']);
    await flush();
    findByText('添加类别', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual(
      configOp(['classes'], [REFUND, INVOICE, { id: 'class_7', name: '', description: '' }]),
    );
  });

  it('panel keeps at least two classes and removes one as a whole-list change', async () => {
    const third: QuestionClass = { id: 'class_3', name: '投诉', description: '' };
    const { root, onApply, props } = setupPanel(classifier([REFUND, INVOICE]));
    await flush();
    expect(buttons(root, '删除类别').every((button) => button.disabled)).toBe(true);
    props.node = classifier([REFUND, INVOICE, third]);
    await flush();
    buttons(root, '删除类别')[1]?.click();
    expect(lastCall(onApply)).toEqual(configOp(['classes'], [REFUND, third]));
  });

  it('panel cannot add past twenty classes', async () => {
    // 直接挂满，不逐个加
    const many = Array.from({ length: CLASSES_MAX }, (_, index) => ({
      id: `class_${index + 1}`,
      name: `c${index}`,
      description: '',
    }));
    const { root } = setupPanel(classifier(many), {}, 'task');
    await flush();
    expect(findByText('添加类别', 'button', root)?.closest('button')?.disabled).toBe(true);
  });

  it('panel reorders classes by dragging the handle or with the arrow keys', async () => {
    const third: QuestionClass = { id: 'class_3', name: '投诉', description: '' };
    const { root, onApply } = setupPanel(classifier([REFUND, INVOICE, third]));
    await flush();
    handles(root)[0]?.dispatchEvent(new Event('dragstart', { bubbles: true }));
    rows(root)[2]?.dispatchEvent(new Event('drop', { bubbles: true, cancelable: true }));
    expect(lastCall(onApply)).toEqual(configOp(['classes'], [INVOICE, third, REFUND]));
    handles(root)[1]?.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true }),
    );
    expect(lastCall(onApply)).toEqual(configOp(['classes'], [INVOICE, REFUND, third]));
    const calls = onApply.mock.calls.length;
    handles(root)[2]?.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }),
    );
    expect(onApply.mock.calls.length).toBe(calls);
  });

  it('panel shows an empty state with no classes', async () => {
    const { root } = setupPanel(classifier([]));
    await flush();
    expect(findByText('暂无类别', 'p', root)).not.toBeUndefined();
  });

  it('panel shows issues under their fields', async () => {
    const paths = [
      '/config/query',
      '/config/classes',
      '/config/classes/1/name',
      '/config/instruction',
      '/config/history_turns',
    ];
    const issue = (path: string): Issue => ({
      code: 'FIELD_REQUIRED',
      level: 'error',
      message: 'x',
      node_id: NODE_ID,
      path,
    });
    setupPanel(classifier([REFUND, INVOICE]), { issues: paths.map(issue) });
    await vi.waitFor(() => {
      expect(paths.map((path) => fieldError(NODE_ID, path))).toEqual(
        paths.map(() => '必填项未填写'),
      );
    });
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const third: QuestionClass = { id: 'class_3', name: '投诉', description: '' };
    const { root, onApply } = setupPanel(classifier([REFUND, INVOICE, third]), { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    expect(handles(root).every((handle) => handle.getAttribute('draggable') === 'false')).toBe(
      true,
    );
    handles(root)[0]?.dispatchEvent(new Event('dragstart', { bubbles: true }));
    rows(root)[2]?.dispatchEvent(new Event('drop', { bubbles: true, cancelable: true }));
    handles(root)[1]?.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true }),
    );
    findByText('添加类别', 'button', root)?.click();
    expect(onApply).not.toHaveBeenCalled();
  });
});
