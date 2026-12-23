/**
 * 待处理项的样例数据（只给 *.test.ts 用）：工具确认、人工输入表单，以及按事件流顺序排的暂停事件。
 */
import type { components } from '@agent-platform/api-client';
import {
  dismissPending,
  initialRunState,
  replacePending,
  type RunState,
} from '@agent-platform/chat-ui';
import type { PendingItem } from '@/api/agentRuns';
import type { PendingHost } from '../useRunStream';

type Schemas = components['schemas'];

const CREATED_AT = '2026-12-22T02:00:00Z';
/** 离现在足够远的截止时间：倒计时走不完 */
export const FAR_DEADLINE = '2099-01-01T00:00:00Z';

export function confirmationItem(
  itemId: string,
  tool: Partial<Schemas['PendingTool']> = {},
  overrides: Partial<Schemas['ToolConfirmationItem']> = {},
): Schemas['ToolConfirmationItem'] {
  return {
    item_id: itemId,
    kind: 'tool_confirmation',
    node_id: 'agent',
    step_id: 's1',
    created_at: CREATED_AT,
    deadline_at: FAR_DEADLINE,
    tool: {
      binding_id: 'bind_1',
      operation: 'create_order',
      title: '创建订单',
      tool_name: '订单系统',
      description: '',
      arguments: { sku: 'A-1', quantity: 2 },
      side_effect: false,
      ...tool,
    },
    ...overrides,
  };
}

export function humanInputItem(
  itemId: string,
  form: Partial<Schemas['PendingForm']> = {},
  overrides: Partial<Schemas['HumanInputItem']> = {},
): Schemas['HumanInputItem'] {
  return {
    item_id: itemId,
    kind: 'human_input',
    node_id: 'review',
    step_id: 's2',
    created_at: CREATED_AT,
    deadline_at: FAR_DEADLINE,
    form: {
      title: '审核草稿',
      content: '',
      fields: [],
      actions: [{ id: 'approve', label: '通过', style: 'primary' }],
      ...form,
    },
    ...overrides,
  };
}

/** 引擎暂停时的事件：节点以 paused 结束，接着是这一批待处理项（agent-v1.md 第 14.7 节） */
export function pauseEvents(items: readonly PendingItem[]): [string, unknown][] {
  const steps = new Map(items.map((item) => [item.node_id, item.step_id]));
  return [
    ...[...steps].map(([nodeId, stepId]): [string, unknown] => [
      'node.end',
      { node_id: nodeId, step_id: stepId, status: 'paused', elapsed_ms: 1 },
    ]),
    ...items.map((item): [string, unknown] => [
      item.kind === 'tool_confirmation' ? 'tool.confirm_required' : 'human_input.required',
      item,
    ]),
  ];
}

/** 不经过事件流的 PendingHost：直接改 target.state，syncPending 是 vi.fn 之类的替身 */
export function hostOver(
  target: { state: RunState },
  syncPending: () => Promise<void>,
): PendingHost {
  return {
    replacePending: (items) => {
      target.state = replacePending(target.state, items);
    },
    dismissPending: (itemId) => {
      target.state = dismissPending(target.state, itemId);
    },
    syncPending,
  };
}

/** 停在这些待处理项上的运行状态（等同刷新后按 GET /runs/{id} 画出来的） */
export function pausedOn(items: readonly PendingItem[]): RunState {
  return replacePending(initialRunState(), items);
}
