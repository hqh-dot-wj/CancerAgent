import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flush, unmountAll } from '@/testing';
import { inputOf, mountNode } from '@/workflow/controls/nodeTesting';
import BindingList from './BindingList.vue';
import type { BindingKind } from './bindingKinds';
import {
  agentTools,
  binding,
  buttonIn,
  lastDialog,
  usableTool,
  withTools,
} from './bindingsTesting';

// 「添加技能」和「添加工具」用同一个弹窗，只列各自那一类（store-v1.md 12.3）

const listToolBindings = vi.fn();
const listUsableTools = vi.fn();

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  listToolBindings: (...args: unknown[]) => listToolBindings(...args),
  listUsableTools: (...args: unknown[]) => listUsableTools(...args),
  listToolOperations: vi.fn().mockResolvedValue([]),
}));

const NAMES = { mcp: '订单', function: '数据清洗', skill: '作品发布' } as const;

async function openDialog(kind: BindingKind, button: string): Promise<void> {
  mountNode(withTools(BindingList, agentTools()), { nodeId: 'agent', selected: [], kind });
  await vi.waitFor(() => expect(buttonIn(document.body, button)).toBeDefined());
  buttonIn(document.body, button)?.click();
  await vi.waitFor(() => expect(listUsableTools).toHaveBeenCalled());
  await flush();
}

function options(label: string): string[] {
  const list = document.getElementById(inputOf(label)?.getAttribute('aria-controls') ?? '');
  return [...(list?.querySelectorAll('.el-select-dropdown__item') ?? [])].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function dialogTitle(): string | undefined {
  return lastDialog().querySelector('.el-dialog__title')?.textContent?.trim();
}

describe('adding bindings by kind', () => {
  beforeEach(() => {
    listToolBindings.mockResolvedValue([]);
    listUsableTools.mockImplementation(({ type }: { type: keyof typeof NAMES }) =>
      Promise.resolve({
        items: [usableTool(type, { type, name: NAMES[type] })],
        next_cursor: null,
      }),
    );
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('offers only skills in the skill group', async () => {
    await openDialog('skill', '添加技能');
    expect(dialogTitle()).toBe('添加技能');
    await vi.waitFor(() => expect(options('技能')).toEqual(['作品发布']));
    expect(listUsableTools.mock.calls.map(([query]) => query)).toEqual([
      { q: undefined, status: 'enabled', type: 'skill' },
    ]);
  });

  it('offers MCP and function tools in the tool group', async () => {
    await openDialog('tool', '添加工具');
    expect(dialogTitle()).toBe('添加工具');
    await vi.waitFor(() => expect(options('工具')).toEqual(['订单', '数据清洗']));
    expect(listUsableTools.mock.calls.map(([query]) => query)).toEqual([
      { q: undefined, status: 'enabled', type: 'mcp' },
      { q: undefined, status: 'enabled', type: 'function' },
    ]);
  });

  it('edits a skill under its own title', async () => {
    listToolBindings.mockResolvedValue([
      binding('sk1', { tool: { ...binding('sk1').tool, type: 'skill', name: '作品发布' } }),
    ]);
    mountNode(withTools(BindingList, agentTools()), {
      nodeId: 'agent',
      selected: [],
      kind: 'skill',
    });
    await vi.waitFor(() => expect(buttonIn(document.body, '编辑')).toBeDefined());
    buttonIn(document.body, '编辑')?.click();
    await flush();
    expect(dialogTitle()).toBe('编辑技能');
    expect(lastDialog().querySelector('.el-form-item__label')?.textContent?.trim()).toBe('技能');
  });
});
