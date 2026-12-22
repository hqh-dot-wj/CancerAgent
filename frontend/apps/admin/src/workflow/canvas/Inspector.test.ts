import { afterEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, type PropType, ref } from 'vue';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import { canvasRegistry, stubSpec } from '@/testing/vueflow';
import { findNode } from '../dsl/graph';
import type { AnyNode, Issue } from '../dsl/types';
import type { AnyNodeSpec } from '../nodes/spec';
import type { InspectorTab } from './context';
import Inspector from './Inspector.vue';
import { createRunBridge, provideRunBridge, type RunBridge } from './runBridge';
import { STUB_FIELD_PATH } from './testing/PanelStub';

const GRAPH = sampleGraph('chat');
const SPECS = [stubSpec('start', { singleton: true }), stubSpec('agent'), stubSpec('answer')];

let hostBridge: RunBridge | null = null;

/** 外面包一层：提供运行的桥，给 run 插槽，接住 v-model:tab */
const Host = defineComponent({
  name: 'InspectorHost',
  props: {
    node: { type: Object as PropType<AnyNode>, required: true },
    readonly: { type: Boolean, default: false },
    issues: { type: Array as PropType<readonly Issue[]>, default: () => [] },
  },
  emits: ['apply', 'action'],
  setup(props, { emit }) {
    if (hostBridge) {
      provideRunBridge(hostBridge);
    }
    const tab = ref<InspectorTab>('config');
    return () =>
      h(
        Inspector,
        {
          graph: GRAPH,
          node: props.node,
          readonly: props.readonly,
          issues: props.issues,
          tab: tab.value,
          'onUpdate:tab': (next: InspectorTab) => {
            tab.value = next;
          },
          onApply: (op: unknown) => emit('apply', op),
          onAction: (action: unknown) => emit('action', action),
        },
        { run: ({ nodeId }: { nodeId: string }) => h('div', { class: 'run-slot' }, nodeId) },
      );
  },
});

function nodeOf(id: string): AnyNode {
  const node = findNode(GRAPH, id);
  if (!node) {
    throw new Error(`样例图里没有 ${id}`);
  }
  return node;
}

function setup(
  options: {
    node?: string;
    readonly?: boolean;
    issues?: Issue[];
    bridge?: RunBridge;
    specs?: readonly AnyNodeSpec[];
  } = {},
) {
  hostBridge = options.bridge ?? null;
  const apply = vi.fn();
  const action = vi.fn();
  const mounted = mount(
    Host,
    {
      node: nodeOf(options.node ?? 'agent'),
      readonly: options.readonly ?? false,
      issues: options.issues ?? [],
      onApply: apply,
      onAction: action,
    },
    {},
    { provide: [canvasRegistry(options.specs ?? SPECS)] },
  );
  return { ...mounted, apply, action };
}

function titleInput(root: HTMLElement): HTMLInputElement | null {
  return root.querySelector<HTMLInputElement>('.inspector-header__title input');
}

function issue(path: string): Issue {
  return { code: 'FIELD_INVALID', level: 'error', message: 'invalid', node_id: 'agent', path };
}

describe('Inspector', () => {
  afterEach(() => {
    unmountAll();
    hostBridge = null;
  });

  it('heads the panel with an editable title, the type name as placeholder, and the node id', () => {
    const { root, apply } = setup();
    expect(titleInput(root)?.placeholder).toBe('智能体');
    expect(titleInput(root)?.maxLength).toBe(50);
    expect(root.querySelector('.inspector-header__id')?.textContent).toBe('agent');
    const input = titleInput(root);
    if (input) {
      typeInto(input, '售后');
    }
    expect(apply).toHaveBeenLastCalledWith({ type: 'node.title', nodeId: 'agent', title: '售后' });
  });

  it('renders the panel of the node type and passes its changes on', () => {
    const { root, apply } = setup();
    expect(root.querySelector('.panel-stub')?.getAttribute('data-node')).toBe('agent');
    findByText('改名', 'button', root)?.click();
    expect(apply).toHaveBeenCalledWith({
      type: 'node.title',
      nodeId: 'agent',
      title: '改过的名字',
    });
  });

  it('is read-only: a disabled panel and title, no changes', () => {
    const { root, apply } = setup({ readonly: true });
    expect(root.querySelector('.panel-stub')?.getAttribute('data-disabled')).toBe('true');
    expect(titleInput(root)?.disabled).toBe(true);
    findByText('改名', 'button', root)?.click();
    expect(apply).not.toHaveBeenCalled();
  });

  it('adds the error policy after the panel only for nodes that support it', async () => {
    expect(setup().root.querySelector('.error-policy-fields')).toBeNull();
    unmountAll();
    const specs = [stubSpec('start'), stubSpec('agent', { supportsErrorPolicy: true })];
    const { root, apply } = setup({ specs });
    const body = root.querySelector('.node-inspector__body');
    expect(body?.lastElementChild?.classList.contains('error-policy-fields')).toBe(true);
    root.querySelector<HTMLElement>('.error-policy-fields .el-switch')?.click();
    // 开关点过以后要等它把 checked 写回去，再卸载
    await flush();
    expect(apply).toHaveBeenLastCalledWith({
      type: 'node.errorPolicy',
      nodeId: 'agent',
      path: [],
      value: { on_error: 'terminate', retry: { max_retries: 2, interval_ms: 1000 } },
    });
    unmountAll();
    const readonly = setup({ specs, readonly: true });
    readonly.root.querySelector<HTMLElement>('.error-policy-fields .el-switch')?.click();
    await flush();
    expect(readonly.apply).not.toHaveBeenCalled();
  });

  it('gives field issues to their fields and lists the rest on top', async () => {
    const issues = [issue(STUB_FIELD_PATH), issue('/config/cases/0/id')];
    const { root } = setup({ issues });
    // 字段挂载后才认领自己的问题
    await flush();
    expect(root.querySelector('.panel-stub__issue')?.textContent).not.toBe('');
    const top = root.querySelectorAll('.unmatched-issues__item');
    expect(top).toHaveLength(1);
  });

  it('offers test and run-from through the bridge, never a test of the start node', () => {
    const bridge = createRunBridge();
    bridge.register({
      testNode: vi.fn(),
      runFrom: vi.fn(),
      canTest: ref(true),
      canRunFrom: ref(true),
    });
    const { root, action } = setup({ bridge });
    root.querySelector<HTMLElement>('[data-action="test"]')?.click();
    expect(action).toHaveBeenCalledWith('test');
    unmountAll();
    const start = setup({ node: 'start', bridge });
    expect(start.root.querySelector('[data-action="test"]')).toBeNull();
    expect(start.root.querySelector('[data-action="runFrom"]')).not.toBeNull();
    unmountAll();
    expect(setup().root.querySelector('.inspector-header__actions')).toBeNull();
  });

  it('shows the run tab once the shown run has the node', async () => {
    const bridge = createRunBridge();
    const { root } = setup({ bridge });
    expect(findByText('运行', '[role="tab"]', root)).toBeUndefined();
    const run = { status: 'failed' as const, elapsedMs: 10, errorCode: 'NODE_TIMEOUT' };
    bridge.setView({ runId: 'r1', baseRunId: null, nodes: new Map([['agent', run]]) });
    await flush();
    findByText('运行', '[role="tab"]', root)?.click();
    await vi.waitFor(() => expect(root.querySelector('.run-slot')?.textContent).toBe('agent'));
  });
});
