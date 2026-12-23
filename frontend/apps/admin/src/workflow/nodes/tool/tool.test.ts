import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ToolBindingOut } from '@/api/toolBindings';
import { flush, typeInto, unmountAll } from '@/testing';
import {
  agentTools,
  binding,
  bindingOperation,
  withTools,
} from '@/views/agents/bindings/bindingsTesting';
import {
  allDisabled,
  chainGraph,
  changeNumber,
  choose,
  fieldError,
  fieldOf,
  inputOf,
  lastCall,
  mountNode,
  stubLayout,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Issue, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import { toolSpec } from '.';
import { outputFieldsOf } from './outputFields';
import ToolCard from './ToolCard.vue';
import ToolPanel from './ToolPanel.vue';

const listToolBindings = vi.fn();
const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  listToolBindings: (...args: unknown[]) => listToolBindings(...args),
  listHttpCredentials: vi.fn().mockResolvedValue([]),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

type ToolConfig = NodeConfigOf<'tool'>;

const NODE_ID = 'tool_1';
const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
const OPERATION_LIMIT_MS = 20000;

const OUTPUT_SCHEMA = {
  type: 'object',
  properties: { orderId: { type: 'string' }, total: { type: 'number' } },
};

const SEARCH = bindingOperation('search', {
  title: '查订单',
  input_schema: {
    type: 'object',
    properties: {
      order_id: { type: 'string', title: '订单号' },
      'a/b': { type: 'number' },
    },
    required: ['order_id'],
  },
  output_schema: OUTPUT_SCHEMA,
  timeout_ms: OPERATION_LIMIT_MS,
});
const REFUND = bindingOperation('refund', {
  title: '退款',
  side_effect: true,
  available: false,
  unavailable_code: 'TOOL_OPERATION_PENDING_REVIEW',
});

const ORDERS = binding('b1', {
  tool: { ...binding('b1').tool, id: 'tool_orders', name: '订单' },
  operations: [SEARCH, REFUND],
});
const ORDERS_TWICE = binding('b2', {
  alias: 'backup',
  tool: { ...ORDERS.tool },
  operations: [SEARCH],
});
const STOPPED = binding('b3', {
  tool: { ...binding('b3').tool, name: '天气', status: 'disabled' },
});

function toolNode(config: Partial<ToolConfig> = {}): NodeOf<'tool'> {
  const base = toolSpec.defaultConfig({ kind: 'task' });
  return { id: NODE_ID, type: 'tool', title: '', config: { ...base, ...config } };
}

function op(path: string[], value: unknown) {
  return { type: 'node.config', nodeId: NODE_ID, path, value };
}

function setupPanel(node: NodeOf<'tool'>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const tools = agentTools();
  const graph = chainGraph('task', [START, node]);
  const panel = withTools(ToolPanel, tools);
  const mounted = mountNode(panel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply, tools };
}

const SELECTED = { binding_id: 'b1', operation: 'search' };

/** 下拉里的项；给了 state 时只要这种状态的（is-disabled 是不能选的） */
function optionsOf(label: string, state = ''): string[] {
  const list = document.getElementById(inputOf(label)?.getAttribute('aria-controls') ?? '');
  return [...(list?.querySelectorAll(`.el-select-dropdown__item${state}`) ?? [])].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function disabledOptions(label: string): string[] {
  return optionsOf(label, '.is-disabled');
}

describe('tool node', () => {
  beforeEach(() => {
    stubLayout();
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
    listToolBindings.mockResolvedValue([ORDERS, STOPPED]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('card shows the tool and the operation title', async () => {
    const node = toolNode(SELECTED);
    const { root } = mountNode(withTools(ToolCard, agentTools()), { node, kind: 'task' });
    await vi.waitFor(() => {
      expect(root.textContent?.trim()).toBe('订单 / 查订单');
    });
    expect(listToolBindings).toHaveBeenCalledTimes(1);
  });

  it('card tells twin bindings apart by alias and falls back to the operation', async () => {
    listToolBindings.mockResolvedValue([ORDERS, ORDERS_TWICE] satisfies ToolBindingOut[]);
    const node = toolNode({ binding_id: 'b2', operation: 'search' });
    const { root } = mountNode(withTools(ToolCard, agentTools()), { node, kind: 'task' });
    await vi.waitFor(() => {
      expect(root.textContent?.trim()).toBe('订单 / backup / 查订单');
    });
    unmountAll();
    const bare = mountNode(ToolCard, { node, kind: 'task' });
    await flush();
    expect(bare.root.textContent?.trim()).toBe('search');
  });

  it('picking a tool resets the operation, arguments, timeout and outputs', async () => {
    listToolBindings.mockResolvedValue([ORDERS, ORDERS_TWICE]);
    const node = toolNode({
      ...SELECTED,
      arguments: { order_id: { value: 'A1' } },
      timeout_ms: 5000,
      output_fields: outputFieldsOf(OUTPUT_SCHEMA),
    });
    const { onApply } = setupPanel(node);
    await flush();
    await choose('工具', '订单 / b1');
    expect(onApply).not.toHaveBeenCalled();
    await choose('工具', '订单 / backup');
    expect(lastCall(onApply)).toEqual(
      op([], {
        binding_id: 'b2',
        operation: '',
        arguments: {},
        timeout_ms: null,
        output_fields: [],
      }),
    );
  });

  it('a disabled tool is shown but cannot be picked', async () => {
    const { onApply } = setupPanel(toolNode());
    await flush();
    await choose('工具', '天气已停用');
    expect(disabledOptions('工具')).toEqual(['天气已停用']);
    expect(onApply).not.toHaveBeenCalled();
  });

  it('leaves skills to the skill node, but still names one that is set here', async () => {
    const skill = binding('sk1', {
      tool: { ...binding('sk1').tool, name: '作品发布', type: 'skill' },
    });
    listToolBindings.mockResolvedValue([ORDERS, skill]);
    const { props } = setupPanel(toolNode());
    await flush();
    await choose('工具', '');
    expect(optionsOf('工具')).toEqual(['订单']);
    props.node = toolNode({ binding_id: 'sk1' });
    await flush();
    expect(optionsOf('工具')).toEqual(['订单', '作品发布']);
  });

  it('picking an operation computes the output fields', async () => {
    const { onApply } = setupPanel(toolNode({ binding_id: 'b1' }));
    await flush();
    await choose('操作', '查订单');
    expect(lastCall(onApply)).toEqual(
      op([], {
        binding_id: 'b1',
        operation: 'search',
        arguments: {},
        timeout_ms: null,
        output_fields: outputFieldsOf(OUTPUT_SCHEMA),
      }),
    );
    expect(outputFieldsOf(OUTPUT_SCHEMA).map((field) => field.name)).toEqual(['order_id', 'total']);
  });

  it('an operation under review is marked and cannot be picked', async () => {
    const { onApply } = setupPanel(toolNode({ binding_id: 'b1' }));
    await flush();
    await choose('操作', '退款待复核');
    expect(disabledOptions('操作')).toEqual(['退款待复核']);
    expect(onApply).not.toHaveBeenCalled();
  });

  it('lists arguments from the input schema and stars the required ones', async () => {
    const node = toolNode({ ...SELECTED, output_fields: outputFieldsOf(OUTPUT_SCHEMA) });
    const { onApply } = setupPanel(node);
    await vi.waitFor(() => {
      expect(fieldOf(NODE_ID, '/config/arguments/order_id')).not.toBeNull();
    });
    const required = fieldOf(NODE_ID, '/config/arguments/order_id');
    expect(required?.classList.contains('is-required')).toBe(true);
    expect(fieldOf(NODE_ID, '/config/arguments/a~1b')?.classList.contains('is-required')).toBe(
      false,
    );
    typeInto(inputOf('订单号')!, 'A1');
    expect(lastCall(onApply)).toEqual(op(['arguments', 'order_id'], { value: 'A1' }));
  });

  it('clearing an argument deletes it', async () => {
    const node = toolNode({
      ...SELECTED,
      arguments: { order_id: { value: 'A1' } },
      output_fields: outputFieldsOf(OUTPUT_SCHEMA),
    });
    const { onApply } = setupPanel(node);
    await vi.waitFor(() => {
      expect(inputOf('订单号')?.value).toBe('A1');
    });
    typeInto(inputOf('订单号')!, '');
    expect(lastCall(onApply)).toEqual(op(['arguments', 'order_id'], undefined));
  });

  it('caps the timeout at the operation limit', async () => {
    const node = toolNode({ ...SELECTED, output_fields: outputFieldsOf(OUTPUT_SCHEMA) });
    const { onApply } = setupPanel(node);
    await vi.waitFor(() => {
      expect(inputOf('超时（毫秒）')?.getAttribute('aria-valuemax')).toBe(
        String(OPERATION_LIMIT_MS),
      );
    });
    changeNumber('超时（毫秒）', '5000');
    expect(lastCall(onApply)).toEqual(op(['timeout_ms'], 5000));
  });

  it('flags stale outputs and refreshes them from the reloaded operation', async () => {
    const node = toolNode({
      ...SELECTED,
      output_fields: [{ name: 'old', key: 'old', type: 'string' }],
    });
    const { onApply } = setupPanel(node);
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/output_fields')).toBe(
        '操作的输出结构变了，请重新选择操作或刷新输出',
      );
    });
    const refresh = [...document.querySelectorAll<HTMLButtonElement>('button')].find(
      (button) => button.textContent?.trim() === '刷新输出',
    );
    refresh?.click();
    await vi.waitFor(() => {
      expect(lastCall(onApply)).toEqual(op(['output_fields'], outputFieldsOf(OUTPUT_SCHEMA)));
    });
    expect(listToolBindings).toHaveBeenCalledTimes(2);
  });

  it('shows issues under their fields', async () => {
    const paths = [
      '/config/binding_id',
      '/config/operation',
      '/config/timeout_ms',
      '/config/arguments/order_id',
      '/config/arguments/a~1b',
    ];
    const issue = (path: string): Issue => ({
      code: 'FIELD_REQUIRED',
      level: 'error',
      message: 'x',
      node_id: NODE_ID,
      path,
    });
    const node = toolNode({ ...SELECTED, output_fields: outputFieldsOf(OUTPUT_SCHEMA) });
    setupPanel(node, { issues: paths.map(issue) });
    await vi.waitFor(() => {
      expect(paths.map((path) => fieldError(NODE_ID, path))).toEqual(
        paths.map(() => '必填项未填写'),
      );
    });
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const node = toolNode({
      ...SELECTED,
      output_fields: [{ name: 'old', key: 'old', type: 'string' }],
    });
    const { root, onApply } = setupPanel(node, { disabled: true });
    await vi.waitFor(() => {
      expect(fieldOf(NODE_ID, '/config/arguments/order_id')).not.toBeNull();
    });
    expect(allDisabled(root)).toBe(true);
    await choose('工具', '订单');
    changeNumber('超时（毫秒）', '5000');
    expect(onApply).not.toHaveBeenCalled();
  });
});
