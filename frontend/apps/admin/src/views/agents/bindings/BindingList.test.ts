import { ElForm } from 'element-plus';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, type PropType } from 'vue';
import { findByText, flush, unmountAll } from '@/testing';
import { allDisabled, fieldError, lastCall, mountNode } from '@/workflow/controls/nodeTesting';
import type { Issue } from '@/workflow/dsl/types';
import { TOOL_BINDING_IDS_MAX } from './bindingForm';
import BindingList from './BindingList.vue';
import {
  acceptConfirm,
  AGENT_ID,
  agentTools,
  binding,
  bindingOperation,
  messageTexts,
  problem,
  withTools,
} from './bindingsTesting';

const listToolBindings = vi.fn();
const deleteToolBinding = vi.fn();

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  listToolBindings: (...args: unknown[]) => listToolBindings(...args),
  deleteToolBinding: (...args: unknown[]) => deleteToolBinding(...args),
  listHttpCredentials: vi.fn().mockResolvedValue([]),
  listUsableTools: vi.fn().mockResolvedValue({ items: [], nextCursor: null }),
  listToolOperations: vi.fn().mockResolvedValue([]),
}));

const NODE_ID = 'agent';
const CONFIRMED = bindingOperation('refund', { side_effect: true, requires_confirmation: true });

const ORDERS = binding('b1', {
  tool: { ...binding('b1').tool, name: '订单' },
  operations: [bindingOperation('search'), CONFIRMED],
});
const PAY = binding('b2', {
  tool: { ...binding('b2').tool, name: '支付' },
  operations: [CONFIRMED],
});
const WEATHER = binding('b3', {
  tool: { ...binding('b3').tool, name: '天气', status: 'disabled' },
});
const OLD = binding('b4', { tool: { ...binding('b4').tool, name: '旧接口', status: 'revoked' } });

/** 包一层 ElForm：只读跟着它的 disabled */
const Host = defineComponent({
  name: 'BindingListHost',
  props: {
    selected: { type: Array as PropType<string[]>, required: true },
    disabled: { type: Boolean, default: false },
  },
  emits: ['update:selected'],
  setup(props, { emit }) {
    return () =>
      h(ElForm, { disabled: props.disabled }, () =>
        h(BindingList, {
          nodeId: NODE_ID,
          selected: props.selected,
          'onUpdate:selected': (ids: string[]) => emit('update:selected', ids),
        }),
      );
  },
});

function setup(selected: string[], extra: Record<string, unknown> = {}, canEdit = true) {
  const onUpdate = vi.fn();
  const tools = agentTools(canEdit);
  const mounted = mountNode(withTools(Host, tools), {
    selected,
    'onUpdate:selected': onUpdate,
    ...extra,
  });
  return { ...mounted, onUpdate, tools };
}

function rowOf(name: string): HTMLElement | undefined {
  return [...document.querySelectorAll<HTMLElement>('.binding-row')].find(
    (row) => row.querySelector('.binding-row__name')?.textContent === name,
  );
}

function checkboxOf(name: string): HTMLInputElement | null | undefined {
  return rowOf(name)?.querySelector<HTMLInputElement>('.el-checkbox__original');
}

function tagsOf(name: string): string[] {
  return [...(rowOf(name)?.querySelectorAll('.el-tag') ?? [])].map(
    (tag) => tag.textContent?.trim() ?? '',
  );
}

describe('BindingList', () => {
  beforeEach(() => {
    listToolBindings.mockResolvedValue([ORDERS, PAY, WEATHER, OLD]);
    deleteToolBinding.mockResolvedValue(undefined);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('lists each binding with its operations, confirmation and status', async () => {
    setup(['b1', 'gone']);
    await vi.waitFor(() => {
      expect(rowOf('订单')).toBeDefined();
    });
    expect(listToolBindings).toHaveBeenCalledWith(AGENT_ID, expect.any(AbortSignal));
    expect(rowOf('订单')?.textContent).toContain('2 个操作');
    expect(tagsOf('订单')).toEqual(['部分需确认']);
    expect(tagsOf('支付')).toEqual(['需确认']);
    expect(tagsOf('天气')).toEqual(['已停用']);
    expect(tagsOf('旧接口')).toEqual(['已吊销']);
    expect(tagsOf('gone')).toEqual(['已删除']);
    expect(checkboxOf('订单')?.checked).toBe(true);
    expect(checkboxOf('支付')?.checked).toBe(false);
  });

  it('checks and unchecks bindings into tool_binding_ids', async () => {
    const { onUpdate } = setup(['b1', 'b1']);
    await vi.waitFor(() => {
      expect(checkboxOf('支付')).toBeTruthy();
    });
    checkboxOf('支付')?.click();
    expect(lastCall(onUpdate)).toEqual(['b1', 'b1', 'b2']);
    const repeated = [...document.querySelectorAll<HTMLElement>('.binding-row')].filter(
      (row) => row.querySelector('.binding-row__name')?.textContent === '订单',
    );
    expect(repeated).toHaveLength(2);
    repeated[1]?.querySelector<HTMLInputElement>('.el-checkbox__original')?.click();
    expect(lastCall(onUpdate)).toEqual(['b1']);
  });

  it('a disabled, revoked or deleted tool can only be unchecked', async () => {
    setup(['b4', 'gone']);
    await vi.waitFor(() => {
      expect(checkboxOf('天气')).toBeTruthy();
    });
    expect(checkboxOf('天气')?.disabled).toBe(true);
    expect(checkboxOf('旧接口')?.disabled).toBe(false);
    expect(checkboxOf('gone')?.disabled).toBe(false);
  });

  it('stops checking more at the limit', async () => {
    const full = Array.from({ length: TOOL_BINDING_IDS_MAX }, (_, index) =>
      index === 0 ? 'b1' : `x${index}`,
    );
    setup(full);
    await vi.waitFor(() => {
      expect(checkboxOf('支付')).toBeTruthy();
    });
    expect(checkboxOf('支付')?.disabled).toBe(true);
    expect(checkboxOf('订单')?.disabled).toBe(false);
  });

  it('deletes a binding after confirming and unchecks it', async () => {
    const { onUpdate } = setup(['b2', 'b1']);
    await vi.waitFor(() => {
      expect(rowOf('订单')).toBeDefined();
    });
    findByText('删除', 'button', rowOf('订单'))?.click();
    const message = await acceptConfirm();
    expect(message).toBe('删除后无法恢复，用到它的节点要重新选择工具。');
    await vi.waitFor(() => {
      expect(rowOf('订单')).toBeUndefined();
    });
    expect(deleteToolBinding).toHaveBeenCalledWith(AGENT_ID, 'b1');
    expect(lastCall(onUpdate)).toEqual(['b2']);
  });

  it('tells why a binding in use cannot be deleted', async () => {
    deleteToolBinding.mockRejectedValue(problem('TOOL_BINDING_IN_USE'));
    const { onUpdate } = setup(['b1']);
    await vi.waitFor(() => {
      expect(rowOf('订单')).toBeDefined();
    });
    findByText('删除', 'button', rowOf('订单'))?.click();
    await acceptConfirm();
    await vi.waitFor(() => {
      expect(messageTexts()).toContain('智能体的线上版本还在用这个绑定');
    });
    expect(rowOf('订单')).toBeDefined();
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it('shows issues under the checked row and by the add button', async () => {
    const issue = (path: string, code: Issue['code']): Issue => ({
      code,
      level: 'error',
      message: 'x',
      node_id: NODE_ID,
      path,
    });
    const issues = [
      issue('/config/tool_binding_ids/1', 'TOOL_BINDING_NOT_FOUND'),
      issue('/config/tool_binding_ids', 'FIELD_REQUIRED'),
    ];
    setup(['b1', 'gone'], { issues });
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/tool_binding_ids/1')).toBe('工具绑定不存在');
    });
    expect(fieldError(NODE_ID, '/config/tool_binding_ids/0')).toBe('');
    expect(fieldError(NODE_ID, '/config/tool_binding_ids')).toBe('必填项未填写');
  });

  it('read-only list cannot be changed', async () => {
    const { root, onUpdate } = setup(['b1'], { disabled: true });
    await vi.waitFor(() => {
      expect(rowOf('订单')).toBeDefined();
    });
    expect(allDisabled(root)).toBe(true);
    checkboxOf('支付')?.click();
    await flush();
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it('viewers without edit only pick bindings', async () => {
    setup([], {}, false);
    await vi.waitFor(() => {
      expect(rowOf('订单')).toBeDefined();
    });
    expect(findByText('添加工具', 'button')).toBeUndefined();
    expect(findByText('编辑', 'button')).toBeUndefined();
    expect(findByText('删除', 'button')).toBeUndefined();
    expect(checkboxOf('订单')?.disabled).toBe(false);
  });

  it('says so when there are no bindings', async () => {
    listToolBindings.mockResolvedValue([]);
    const { root } = setup([]);
    await vi.waitFor(() => {
      expect(root.textContent).toContain('暂无工具');
    });
  });
});
