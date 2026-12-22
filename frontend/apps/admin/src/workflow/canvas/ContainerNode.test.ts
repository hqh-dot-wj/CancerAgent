import { afterEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, type PropType } from 'vue';
import { flush, menuItemOf, mount, unmountAll } from '@/testing';
import { fakeDraftEditor, provideFakeEditor, sampleGraph } from '@/testing/draftEditor';
import {
  CANVAS_STYLE,
  canvasRegistry,
  mockVueFlow,
  STATIC_CANVAS,
  stubSpec,
} from '@/testing/vueflow';
import type { GraphOp } from '../dsl/graph';
import type { AnyNode, Graph } from '../dsl/types';
import { DEFAULT_CONTAINER_SIZE } from './layout';
import { type CanvasNodeRun, createRunBridge, provideRunBridge, type RunBridge } from './runBridge';
import WorkflowCanvas from './WorkflowCanvas.vue';

mockVueFlow();

const SPECS = [
  stubSpec('start', { singleton: true, allowInContainer: false }),
  stubSpec('agent'),
  stubSpec('answer', { kinds: ['chat'], allowInContainer: false }),
  stubSpec('template'),
  stubSpec('loop', { container: true, allowInContainer: false }),
];

let hostBridge: RunBridge | null = null;

const Host = defineComponent({
  name: 'ContainerCanvasHost',
  props: {
    graph: { type: Object as PropType<Graph>, required: true },
    readonly: { type: Boolean, default: false },
  },
  emits: ['apply'],
  setup(props, { emit }) {
    if (hostBridge) {
      provideRunBridge(hostBridge);
    }
    return () =>
      h('div', { style: CANVAS_STYLE }, [
        h(WorkflowCanvas, {
          graph: props.graph,
          readonly: props.readonly,
          onApply: (op: GraphOp) => emit('apply', op),
        }),
      ]);
  },
});

/** 样例图（开始 → 智能体 → 回复）里，智能体后面接一个循环 loop_1，里面一个模板 tpl_in */
function loopGraph(): Graph {
  const base = sampleGraph('chat');
  const loop = { id: 'loop_1', type: 'loop', title: '', parent_id: null, error_policy: null };
  const inner = { id: 'tpl_in', type: 'template', title: '', parent_id: 'loop_1' };
  return {
    ...base,
    nodes: [...(base.nodes ?? []), loop as AnyNode, { ...inner, error_policy: null } as AnyNode],
    edges: [
      ...(base.edges ?? []),
      { source: 'agent', source_handle: 'out', target: 'loop_1' },
      { source: 'loop_1', source_handle: 'body', target: 'tpl_in' },
    ],
    layout: {
      start: { x: 0, y: 0 },
      agent: { x: 280, y: 0 },
      answer: { x: 1200, y: 0 },
      loop_1: { x: 560, y: 0, ...DEFAULT_CONTAINER_SIZE },
      tpl_in: { x: 64, y: 80 },
    },
  };
}

function setup(readonly = false, bridge: RunBridge | null = null) {
  hostBridge = bridge;
  const apply = vi.fn();
  const mounted = mount(
    Host,
    { graph: loopGraph(), readonly, onApply: apply },
    {},
    { provide: [STATIC_CANVAS, canvasRegistry(SPECS), provideFakeEditor(fakeDraftEditor())] },
  );
  return { ...mounted, apply };
}

function flowNode(root: HTMLElement, id: string): HTMLElement | null {
  return root.querySelector<HTMLElement>(`.vue-flow__node[data-id="${id}"]`);
}

function paletteTypes(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.canvas-palette__item')].map(
    (item) => item.getAttribute('data-type') ?? '',
  );
}

async function drawn(root: HTMLElement): Promise<void> {
  await vi.waitFor(() => expect(root.querySelectorAll('.vue-flow__edge')).toHaveLength(4));
}

describe('containers on the canvas', () => {
  afterEach(() => {
    unmountAll();
    hostBridge = null;
  });

  it('draws the container as a region with its size, the inner node in a frame', async () => {
    const { root } = setup();
    await drawn(root);
    const container = flowNode(root, 'loop_1');
    expect(container?.querySelector('.container-node__title')?.textContent).toBe('循环');
    expect(container?.style.width).toBe(`${DEFAULT_CONTAINER_SIZE.width}px`);
    expect(container?.querySelector('.container-node__body .outlet-handle')).not.toBeNull();
    expect(container?.querySelector('.vue-flow__resize-control')).not.toBeNull();
    expect(flowNode(root, 'tpl_in')?.querySelector('.node-frame__title')?.textContent).toBe('模板');
  });

  it('offers only nodes that can go inside from the body「+」and inner outlets', async () => {
    const { root, apply } = setup();
    await drawn(root);
    const trigger = flowNode(root, 'loop_1')?.querySelector<HTMLElement>(
      '.container-node__body .add-node-menu__trigger',
    );
    trigger?.click();
    await flush();
    expect(menuItemOf(trigger, '回复')).toBeUndefined();
    expect(menuItemOf(trigger, '循环')).toBeUndefined();
    menuItemOf(trigger, '模板')?.click();
    await flush();
    expect(apply).toHaveBeenLastCalledWith(
      expect.objectContaining({
        type: 'node.add',
        node: expect.objectContaining({ parent_id: 'loop_1' }),
        edge: { source: 'loop_1', source_handle: 'body', target: 'template_1' },
      }),
    );
  });

  it('adds palette nodes into the selected container', async () => {
    const { root, apply } = setup();
    await drawn(root);
    expect(paletteTypes(root)).toContain('answer');
    flowNode(root, 'loop_1')?.click();
    await flush();
    expect(paletteTypes(root)).toEqual(['agent', 'template']);
    root.querySelector<HTMLElement>('.canvas-palette__item[data-type="template"]')?.click();
    expect(apply).toHaveBeenLastCalledWith(
      expect.objectContaining({
        type: 'node.add',
        node: expect.objectContaining({ id: 'template_1', parent_id: 'loop_1' }),
      }),
    );
  });

  it('shows the round of a node inside on its badge', async () => {
    const bridge = createRunBridge();
    const { root } = setup(false, bridge);
    await drawn(root);
    const running: CanvasNodeRun = { status: 'running', elapsedMs: null, errorCode: null };
    const view = (total: number | null) => ({
      runId: 'r1',
      baseRunId: null,
      nodes: new Map<string, CanvasNodeRun>([
        ['loop_1', running],
        ['tpl_in', { ...running, round: { index: 1, total } }],
      ]),
    });
    const badge = (id: string) => flowNode(root, id)?.querySelector('.node-run-badge__round');
    bridge.setView(view(3));
    await flush();
    expect(badge('tpl_in')?.textContent).toBe('第 2 / 3 轮');
    expect(badge('loop_1')).toBeNull();
    expect(flowNode(root, 'loop_1')?.querySelector('.node-run-badge')).not.toBeNull();
    bridge.setView(view(null));
    await flush();
    expect(badge('tpl_in')?.textContent).toBe('第 2 轮');
  });

  it('cannot be resized read-only', async () => {
    const { root } = setup(true);
    await drawn(root);
    expect(flowNode(root, 'loop_1')?.querySelector('.vue-flow__resize-control')).toBeNull();
  });
});
