import { afterEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, type PropType, ref, shallowRef } from 'vue';
import { findByText, flush, menuItemOf, mount, unmountAll } from '@/testing';
import { fakeDraftEditor, provideFakeEditor, sampleGraph } from '@/testing/draftEditor';
import {
  CANVAS_STYLE,
  canvasRegistry,
  mockVueFlow,
  STATIC_CANVAS,
  stubSpec,
} from '@/testing/vueflow';
import type { GraphOp } from '../dsl/graph';
import type { AnyNode, Graph, Issue, NodeOf } from '../dsl/types';
import { createRunBridge, provideRunBridge, type RunBridge } from './runBridge';
import { STUB_FIELD_PATH } from './testing/PanelStub';
import WorkflowCanvas from './WorkflowCanvas.vue';

mockVueFlow();

const SPECS = [
  stubSpec('start', { singleton: true, allowInContainer: false }),
  stubSpec('agent'),
  stubSpec('answer', { kinds: ['chat'], allowInContainer: false }),
  stubSpec('if_else'),
  stubSpec('template'),
];

let hostBridge: RunBridge | null = null;
const canvasApi = shallowRef<InstanceType<typeof WorkflowCanvas>>();

/** 外面包一层：提供运行的桥、给 run 插槽、拿到画布 expose 的方法 */
const Host = defineComponent({
  name: 'CanvasHost',
  props: {
    graph: { type: Object as PropType<Graph>, required: true },
    readonly: { type: Boolean, default: false },
    issues: { type: Array as PropType<readonly Issue[]>, default: () => [] },
  },
  emits: ['apply'],
  setup(props, { emit }) {
    if (hostBridge) {
      provideRunBridge(hostBridge);
    }
    return () =>
      h('div', { style: CANVAS_STYLE }, [
        h(
          WorkflowCanvas,
          {
            ref: canvasApi,
            graph: props.graph,
            readonly: props.readonly,
            issues: props.issues,
            onApply: (op: GraphOp) => emit('apply', op),
          },
          { run: ({ nodeId }: { nodeId: string }) => h('div', { class: 'run-slot' }, nodeId) },
        ),
      ]);
  },
});

interface SetupOptions {
  graph?: Graph;
  readonly?: boolean;
  issues?: Issue[];
  bridge?: RunBridge;
}

function setup(options: SetupOptions = {}) {
  hostBridge = options.bridge ?? null;
  const editor = fakeDraftEditor();
  const undo = vi.spyOn(editor, 'undo');
  const redo = vi.spyOn(editor, 'redo');
  const apply = vi.fn();
  const mounted = mount(
    Host,
    {
      graph: options.graph ?? sampleGraph('chat'),
      readonly: options.readonly ?? false,
      issues: options.issues ?? [],
      onApply: apply,
    },
    {},
    { provide: [STATIC_CANVAS, canvasRegistry(SPECS), provideFakeEditor(editor)] },
  );
  return { ...mounted, apply, undo, redo };
}

/** 桥上登记了能点的试跑、从这里运行 */
function runBridge() {
  const bridge = createRunBridge();
  const actions = {
    testNode: vi.fn(),
    runFrom: vi.fn(),
    canTest: ref(true),
    canRunFrom: ref(true),
  };
  bridge.register(actions);
  return { bridge, actions };
}

function flowNode(root: HTMLElement, id: string): HTMLElement | null {
  return root.querySelector<HTMLElement>(`.vue-flow__node[data-id="${id}"]`);
}

async function drawn(root: HTMLElement, edges: number): Promise<void> {
  await vi.waitFor(() => expect(root.querySelectorAll('.vue-flow__edge')).toHaveLength(edges));
}

async function select(root: HTMLElement, id: string): Promise<void> {
  flowNode(root, id)?.click();
  await flush();
}

async function openMenu(root: HTMLElement, id: string): Promise<string[]> {
  flowNode(root, id)?.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, clientX: 10 }));
  await flush();
  return [...root.querySelectorAll('.node-menu__item')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function press(target: Element | null | undefined, init: KeyboardEventInit): void {
  target?.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, ...init }));
}

function branchGraph(): Graph {
  const base = sampleGraph('chat');
  const branch: NodeOf<'if_else'> = {
    id: 'if_1',
    type: 'if_else',
    title: '',
    parent_id: null,
    error_policy: null,
    config: { cases: [{ id: 'case_1' }] },
  };
  return {
    ...base,
    nodes: [...(base.nodes ?? []), branch],
    edges: [
      ...(base.edges ?? []),
      { source: 'agent', source_handle: 'out', target: 'if_1' },
      { source: 'if_1', source_handle: 'case_1', target: 'answer' },
    ],
  };
}

describe('WorkflowCanvas', () => {
  afterEach(() => {
    unmountAll();
    hostBridge = null;
  });

  it('draws every node in its frame and the edges between them', async () => {
    const { root } = setup();
    await drawn(root, 2);
    const titles = [...root.querySelectorAll('.node-frame__title')].map((item) => item.textContent);
    expect(titles).toEqual(['开始', '智能体', '回复']);
    expect(root.querySelectorAll('.card-stub')).toHaveLength(3);
    expect(flowNode(root, 'start')?.querySelector('.node-frame__inlet')).toBeNull();
    expect(flowNode(root, 'agent')?.querySelector('.node-frame__inlet')).not.toBeNull();
    expect(flowNode(root, 'answer')?.querySelector('.outlet-handle')).not.toBeNull();
  });

  it('lets the card draw several outlets and keeps unknown types read-only', async () => {
    const graph = branchGraph();
    const llm: AnyNode = {
      id: 'llm_1',
      type: 'llm',
      title: '',
      parent_id: null,
      error_policy: null,
    };
    const { root } = setup({ graph: { ...graph, nodes: [...(graph.nodes ?? []), llm] } });
    await drawn(root, 4);
    const outlets = flowNode(root, 'if_1')?.querySelectorAll('.outlet-row .outlet-handle');
    expect([...(outlets ?? [])].map((item) => item.getAttribute('data-handleid'))).toEqual([
      'case_1',
      'else',
    ]);
    expect(flowNode(root, 'llm_1')?.textContent).toContain('暂不支持的节点');
  });

  it('marks the nodes and edges that have issues', async () => {
    const edge = { source: 'start', source_handle: 'out', target: 'agent' };
    const issues: Issue[] = [
      { code: 'FIELD_REQUIRED', level: 'error', message: '必填', node_id: 'agent', path: '/x' },
      { code: 'CYCLE', level: 'error', message: '成环', node_id: 'start', edge },
    ];
    const { root } = setup({ issues });
    await drawn(root, 2);
    expect(flowNode(root, 'agent')?.querySelector('.node-issue-dot.is-error')).not.toBeNull();
    expect(flowNode(root, 'answer')?.querySelector('.node-issue-dot')).toBeNull();
    expect(root.querySelectorAll('.vue-flow__edge.is-faulty')).toHaveLength(1);
  });

  it('opens the panel of the clicked node and applies its changes', async () => {
    const { root, apply } = setup();
    await drawn(root, 2);
    await select(root, 'agent');
    expect(root.querySelector('.panel-stub')?.getAttribute('data-node')).toBe('agent');
    expect(root.querySelector('.panel-stub')?.getAttribute('data-disabled')).toBe('false');
    findByText('改名', 'button', root)?.click();
    expect(apply).toHaveBeenCalledWith({
      type: 'node.title',
      nodeId: 'agent',
      title: '改过的名字',
    });
  });

  it('adds a node from the palette; what is already there is not offered', async () => {
    const { root, apply } = setup();
    await drawn(root, 2);
    expect(root.querySelector('.canvas-palette__item[data-type="start"]')).toBeNull();
    root.querySelector<HTMLElement>('.canvas-palette__item[data-type="template"]')?.click();
    expect(apply).toHaveBeenLastCalledWith(
      expect.objectContaining({
        type: 'node.add',
        node: expect.objectContaining({ id: 'template_1', type: 'template' }),
      }),
    );
  });

  it('adds a node after an outlet from its「+」menu', async () => {
    const { root, apply } = setup();
    await drawn(root, 2);
    const trigger = flowNode(root, 'agent')?.querySelector<HTMLElement>('.add-node-menu__trigger');
    trigger?.click();
    await flush();
    menuItemOf(trigger, '模板')?.click();
    await flush();
    expect(apply).toHaveBeenLastCalledWith(
      expect.objectContaining({
        type: 'node.add',
        edge: { source: 'agent', source_handle: 'out', target: 'template_1' },
      }),
    );
  });

  it('copies and deletes from the context menu; the start node has neither', async () => {
    const { root, apply } = setup();
    await drawn(root, 2);
    expect(await openMenu(root, 'start')).toEqual([]);
    expect(await openMenu(root, 'agent')).toEqual(['复制', '删除']);
    findByText('复制', '[role="menuitem"]', root)?.click();
    expect(apply).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'node.duplicate', nodeId: 'agent', newId: 'agent_1' }),
    );
    await openMenu(root, 'agent');
    findByText('删除', '[role="menuitem"]', root)?.click();
    await flush();
    expect(apply).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'nodes.remove', nodeIds: ['agent'] }),
    );
    expect(root.querySelector('.node-menu')).toBeNull();
  });

  it('offers test runs through the bridge, never on the start node', async () => {
    const { bridge, actions } = runBridge();
    const { root } = setup({ bridge });
    await drawn(root, 2);
    expect(await openMenu(root, 'start')).toEqual(['从这里运行']);
    expect(await openMenu(root, 'agent')).toEqual(['试跑', '从这里运行', '复制', '删除']);
    findByText('从这里运行', '[role="menuitem"]', root)?.click();
    expect(actions.runFrom).toHaveBeenCalledWith('agent');
    await select(root, 'start');
    expect(root.querySelector('.inspector-header [data-action="test"]')).toBeNull();
    expect(root.querySelector('.inspector-header [data-action="runFrom"]')).not.toBeNull();
  });

  it('shows the run state and follows a test run to the run tab', async () => {
    const { bridge, actions } = runBridge();
    const { root } = setup({ bridge });
    await drawn(root, 2);
    expect(root.querySelector('.node-run-badge')).toBeNull();
    await select(root, 'agent');
    root.querySelector<HTMLElement>('.inspector-header [data-action="test"]')?.click();
    expect(actions.testNode).toHaveBeenCalledWith('agent');
    const run = { status: 'succeeded' as const, elapsedMs: 1200, errorCode: null };
    bridge.setView({ runId: 'r1', baseRunId: null, nodes: new Map([['agent', run]]) });
    await flush();
    expect(flowNode(root, 'agent')?.querySelector('.node-run-badge')?.textContent).toContain(
      '成功',
    );
    await vi.waitFor(() => expect(root.querySelector('.run-slot')?.textContent).toBe('agent'));
  });

  it('stays on the settings when a full run comes in', async () => {
    const { bridge } = runBridge();
    const { root } = setup({ bridge });
    await drawn(root, 2);
    await select(root, 'agent');
    const run = { status: 'succeeded' as const, elapsedMs: 1, errorCode: null };
    const nodes = new Map([
      ['start', run],
      ['agent', run],
    ]);
    bridge.setView({ runId: 'r2', baseRunId: null, nodes });
    await flush();
    expect(findByText('运行', '[role="tab"]', root)).toBeDefined();
    expect(root.querySelector('.run-slot')).toBeNull();
  });

  it('is read-only: no palette, no「+」, no menu, a disabled panel and no shortcuts', async () => {
    const { root, apply } = setup({ readonly: true });
    await drawn(root, 2);
    expect(root.querySelector('.canvas-palette')).toBeNull();
    expect(root.querySelector('.add-node-menu__trigger')).toBeNull();
    expect(await openMenu(root, 'agent')).toEqual([]);
    await select(root, 'agent');
    expect(root.querySelector('.panel-stub')?.getAttribute('data-disabled')).toBe('true');
    press(flowNode(root, 'agent'), { key: 'Delete' });
    expect(apply).not.toHaveBeenCalled();
  });

  it('deletes the selection on the canvas and passes undo and redo to the editor', async () => {
    const { root, apply, undo, redo } = setup();
    await drawn(root, 2);
    await select(root, 'agent');
    press(root.querySelector('.node-inspector'), { key: 'Delete' });
    expect(apply).not.toHaveBeenCalled();
    press(flowNode(root, 'agent'), { key: 'Delete' });
    expect(apply).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'nodes.remove', nodeIds: ['agent'] }),
    );
    press(flowNode(root, 'agent'), { key: 'z', ctrlKey: true });
    expect(undo).toHaveBeenCalledTimes(1);
    press(root.querySelector('.panel-stub__input'), { key: 'z', ctrlKey: true });
    expect(undo).toHaveBeenCalledTimes(1);
    press(root.querySelector('.node-inspector'), { key: 'z', ctrlKey: true, shiftKey: true });
    expect(redo).toHaveBeenCalledTimes(1);
  });

  it('locates an issue: opens the node panel and focuses the field, or the flow settings', async () => {
    const { root } = setup();
    await drawn(root, 2);
    expect(canvasApi.value?.focusField('agent', STUB_FIELD_PATH)).toBe(true);
    await vi.waitFor(() =>
      expect(document.activeElement?.classList.contains('panel-stub__input')).toBe(true),
    );
    expect(root.querySelector('.panel-stub')?.getAttribute('data-node')).toBe('agent');
    expect(canvasApi.value?.focusField('gone', null)).toBe(false);
    expect(canvasApi.value?.focusField(null, null)).toBe(false);
    expect(canvasApi.value?.focusField(null, '/limits/max_node_executions')).toBe(true);
    await flush();
    expect(root.querySelector('.graph-settings')).not.toBeNull();
    expect(root.querySelector('.node-inspector')).toBeNull();
  });

  it('switches between the flow settings and the node panel', async () => {
    const { root } = setup();
    await drawn(root, 2);
    canvasApi.value?.toggleSettings();
    await flush();
    expect(root.querySelector('.graph-settings')).not.toBeNull();
    expect(canvasApi.value?.settingsOpen).toBe(true);
    await select(root, 'agent');
    expect(root.querySelector('.graph-settings')).toBeNull();
    expect(root.querySelector('.node-inspector')).not.toBeNull();
    canvasApi.value?.closePanel();
    await flush();
    expect(canvasApi.value?.panelOpen).toBe(false);
  });
});
