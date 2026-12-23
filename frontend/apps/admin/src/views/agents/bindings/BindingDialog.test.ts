import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ToolBindingOut } from '@/api/toolBindings';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { choose } from '@/workflow/controls/nodeTesting';
import BindingDialog from './BindingDialog.vue';
import {
  AGENT_ID,
  binding,
  bindingOperation,
  inputNamed,
  lastDialog,
  problem,
  toolOperation,
  usableTool,
} from './bindingsTesting';

const listUsableTools = vi.fn();
const listToolOperations = vi.fn();
const createToolBinding = vi.fn();
const updateToolBinding = vi.fn();

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  listUsableTools: (...args: unknown[]) => listUsableTools(...args),
  listToolOperations: (...args: unknown[]) => listToolOperations(...args),
  createToolBinding: (...args: unknown[]) => createToolBinding(...args),
  updateToolBinding: (...args: unknown[]) => updateToolBinding(...args),
}));

const SHARED = usableTool('t1', { name: '订单' });
const BEARER = usableTool('t2', {
  name: '支付',
  credential_mode: 'per_binding',
  auth_kind: 'bearer',
});
const HEADERS = usableTool('t3', {
  name: '短信',
  credential_mode: 'per_binding',
  auth_kind: 'headers',
  auth_header_names: ['X-Key', 'X-Secret'],
});
const SEARCH = toolOperation('search', { title: '查询' });
const REFUND = toolOperation('refund', { title: '退款', side_effect: true });

function setup(existing: ToolBindingOut | null = null) {
  const onSaved = vi.fn();
  const onUpdate = vi.fn();
  const mounted = mount(BindingDialog, {
    modelValue: true,
    'onUpdate:modelValue': onUpdate,
    agentId: AGENT_ID,
    binding: existing,
    onSaved,
  });
  return { ...mounted, onSaved, onUpdate };
}

function operationRow(title: string): HTMLElement | undefined {
  return [...lastDialog().querySelectorAll<HTMLElement>('.binding-operations__row')].find(
    (row) => row.querySelector('.binding-operations__title')?.textContent === title,
  );
}

function operationTags(title: string): string[] {
  return [...(operationRow(title)?.querySelectorAll('.el-tag') ?? [])].map(
    (tag) => tag.textContent?.trim() ?? '',
  );
}

function checkOperation(title: string): void {
  operationRow(title)?.querySelector<HTMLInputElement>('.el-checkbox__original')?.click();
}

function saveButton(): HTMLButtonElement {
  return findByText('保存', 'button', lastDialog()) as HTMLButtonElement;
}

async function pickTool(name: string): Promise<void> {
  await vi.waitFor(() => {
    expect(listUsableTools).toHaveBeenCalled();
  });
  await flush();
  await choose('工具', name);
  await vi.waitFor(() => {
    expect(lastDialog().querySelector('.binding-operations__row')).not.toBeNull();
  });
}

describe('BindingDialog', () => {
  beforeEach(() => {
    listUsableTools.mockResolvedValue({ items: [SHARED, BEARER, HEADERS], nextCursor: null });
    listToolOperations.mockResolvedValue([SEARCH, REFUND]);
    createToolBinding.mockImplementation((_agent: string, body: { tool_id: string }) =>
      Promise.resolve(binding('new', { tool: { ...binding('new').tool, id: body.tool_id } })),
    );
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('adds a tool: pick it, enable operations, save', async () => {
    const { onSaved, onUpdate } = setup();
    await flush();
    expect(lastDialog().querySelector('.el-dialog__title')?.textContent).toBe('添加工具');
    expect(listUsableTools).toHaveBeenCalledWith(
      { q: undefined, status: 'enabled' },
      expect.any(AbortSignal),
    );
    expect(saveButton().disabled).toBe(true);
    await pickTool('订单');
    expect(listToolOperations).toHaveBeenCalledWith('t1', expect.any(AbortSignal));
    expect(operationTags('查询')).toEqual([]);
    expect(operationTags('退款')).toEqual(['有副作用', '需确认']);
    checkOperation('查询');
    await flush();
    expect(saveButton().disabled).toBe(false);
    saveButton().click();
    await vi.waitFor(() => {
      expect(onSaved).toHaveBeenCalled();
    });
    expect(createToolBinding).toHaveBeenCalledWith(
      AGENT_ID,
      { tool_id: 't1', enabled_operations: ['search'], require_confirmation: false },
      expect.any(String),
    );
    expect(lastCallOf(onUpdate)).toBe(false);
  });

  it('confirmation covers the operations without side effects', async () => {
    setup();
    await pickTool('订单');
    lastDialog().querySelector<HTMLElement>('.el-switch')?.click();
    await flush();
    expect(operationTags('查询')).toEqual(['需确认']);
    checkOperation('查询');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(createToolBinding).toHaveBeenCalled();
    });
    expect(createToolBinding.mock.calls[0]?.[1]).toMatchObject({ require_confirmation: true });
  });

  it('a per-binding bearer tool needs a token', async () => {
    setup();
    await pickTool('支付');
    checkOperation('查询');
    await flush();
    const token = inputNamed('token', lastDialog());
    expect(token.type).toBe('password');
    expect(saveButton().disabled).toBe(true);
    typeInto(token, 'sk-live');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(createToolBinding).toHaveBeenCalled();
    });
    expect(createToolBinding.mock.calls[0]?.[1]).toMatchObject({
      tool_id: 't2',
      config_override: { credential: { token: 'sk-live' } },
    });
  });

  it('a per-binding header tool asks for each header', async () => {
    setup();
    await pickTool('短信');
    checkOperation('查询');
    typeInto(inputNamed('header:X-Key', lastDialog()), 'k');
    await flush();
    expect(saveButton().disabled).toBe(true);
    typeInto(inputNamed('header:X-Secret', lastDialog()), 's');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(createToolBinding).toHaveBeenCalled();
    });
    expect(createToolBinding.mock.calls[0]?.[1]).toMatchObject({
      config_override: { credential: { headers: { 'X-Key': 'k', 'X-Secret': 's' } } },
    });
  });

  it('checks the alias and shows a duplicate under it', async () => {
    createToolBinding.mockRejectedValue(problem('BINDING_ALIAS_DUPLICATE'));
    setup();
    await pickTool('订单');
    checkOperation('查询');
    const alias = inputNamed('alias', lastDialog());
    typeInto(alias, 'Orders_');
    await flush();
    expect(alias.value).toBe('orders_');
    saveButton().click();
    await vi.waitFor(() => {
      expect(lastDialog().textContent).toContain('不能以下划线结尾');
    });
    expect(createToolBinding).not.toHaveBeenCalled();
    typeInto(alias, 'orders');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(lastDialog().textContent).toContain('这个智能体里已有同样的别名');
    });
    expect(createToolBinding.mock.calls[0]?.[1]).toMatchObject({ alias: 'orders' });
  });

  it('edits a binding: alias fixed, credential replaced on demand', async () => {
    const pending = bindingOperation('legacy', {
      title: '旧查询',
      available: false,
      unavailable_code: 'TOOL_OPERATION_PENDING_REVIEW',
    });
    const existing = binding('b1', {
      alias: 'pay',
      tool: { ...BEARER },
      operations: [bindingOperation('search', { title: '查询' }), pending],
      credential: { configured: true, hint: 'sk-…ve' },
    });
    updateToolBinding.mockResolvedValue(existing);
    const { onSaved } = setup(existing);
    await vi.waitFor(() => {
      expect(operationRow('旧查询')).toBeDefined();
    });
    expect(lastDialog().querySelector('.el-dialog__title')?.textContent).toBe('编辑工具');
    expect(inputNamed('alias', lastDialog()).disabled).toBe(true);
    expect(operationTags('旧查询')).toEqual(['待复核']);
    expect(lastDialog().textContent).toContain('sk-…ve');
    expect(inputNamed('token', lastDialog())).toBeNull();
    findByText('更换凭据', 'button', lastDialog())?.click();
    await flush();
    expect(saveButton().disabled).toBe(true);
    typeInto(inputNamed('token', lastDialog()), 'sk-new');
    checkOperation('旧查询');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(onSaved).toHaveBeenCalledWith(existing);
    });
    expect(updateToolBinding).toHaveBeenCalledWith(AGENT_ID, existing, {
      enabled_operations: ['search'],
      require_confirmation: false,
      config_override: { credential: { token: 'sk-new' } },
    });
  });

  it('cannot be closed while saving', async () => {
    let finish: (saved: ToolBindingOut) => void = () => undefined;
    updateToolBinding.mockReturnValue(
      new Promise<ToolBindingOut>((resolve) => {
        finish = resolve;
      }),
    );
    const existing = binding('b1');
    const { onSaved, onUpdate } = setup(existing);
    await flush();
    saveButton().click();
    await flush();
    const cancel = findByText('取消', 'button', lastDialog()) as HTMLButtonElement;
    expect(cancel.disabled).toBe(true);
    expect(lastDialog().querySelector('.el-dialog__headerbtn')).toBeNull();
    document.dispatchEvent(new KeyboardEvent('keydown', { code: 'Escape', key: 'Escape' }));
    await flush();
    // 离场动画放完才 emit，所以另看它有没有开始关
    expect(lastDialog().closest('.is-closing')).toBeNull();
    expect(onUpdate).not.toHaveBeenCalled();

    finish(existing);
    await vi.waitFor(() => expect(onSaved).toHaveBeenCalledWith(existing));
    expect(lastCallOf(onUpdate)).toBe(false);
  });

  it('tells why an edit is refused while live versions use the binding', async () => {
    updateToolBinding.mockRejectedValue(problem('TOOL_BINDING_IN_USE'));
    const existing = binding('b1', {
      tool: { ...SHARED },
      operations: [bindingOperation('search', { title: '查询' })],
    });
    const { onSaved } = setup(existing);
    await vi.waitFor(() => {
      expect(operationRow('退款')).toBeDefined();
    });
    checkOperation('退款');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(lastDialog().querySelector('.el-alert')?.textContent).toContain(
        '智能体的线上版本还在用这个绑定',
      );
    });
    expect(onSaved).not.toHaveBeenCalled();
  });
});

function lastCallOf(fn: { mock: { calls: readonly (readonly unknown[])[] } }): unknown {
  return fn.mock.calls.at(-1)?.[0];
}
