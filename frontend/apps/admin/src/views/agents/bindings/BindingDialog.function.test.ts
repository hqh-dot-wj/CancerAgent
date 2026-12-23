import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ToolBindingOut } from '@/api/toolBindings';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { functionConfig, issuesProblem } from '@/views/tools/function/functionFixtures';
import { choose } from '@/workflow/controls/nodeTesting';
import BindingDialog from './BindingDialog.vue';
import {
  AGENT_ID,
  binding,
  bindingOperation,
  inputNamed,
  lastDialog,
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

const FUNCTION_TOOL = {
  id: 'fn1',
  name: '大写',
  type: 'function' as const,
  status: 'enabled' as const,
  credential_mode: 'per_binding' as const,
  auth_kind: 'none' as const,
  auth_header_names: [],
};
const MISSING_CONFIG = bindingOperation('upper', {
  available: false,
  unavailable_code: 'FUNCTION_CONFIG_MISSING',
});

function functionBinding(extra: Partial<ToolBindingOut> = {}): ToolBindingOut {
  return binding('b1', {
    tool: FUNCTION_TOOL,
    operations: [MISSING_CONFIG],
    function_config: functionConfig({ config: {}, missing: ['base_url', 'api_key'] }),
    ...extra,
  });
}

function setup(existing: ToolBindingOut | null) {
  const onSaved = vi.fn();
  const mounted = mount(BindingDialog, {
    modelValue: true,
    'onUpdate:modelValue': (value: boolean) => {
      mounted.props.modelValue = value;
    },
    agentId: AGENT_ID,
    binding: existing,
    onSaved,
  });
  return { ...mounted, onSaved };
}

function errorOf(name: string): string {
  const item = inputNamed(name, lastDialog()).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

function saveButton(): HTMLButtonElement {
  return findByText('保存', 'button', lastDialog()) as HTMLButtonElement;
}

describe('BindingDialog with function tools', () => {
  beforeEach(() => {
    listUsableTools.mockResolvedValue({
      items: [usableTool('fn1', { ...FUNCTION_TOOL })],
      nextCursor: null,
    });
    listToolOperations.mockResolvedValue([toolOperation('upper')]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('fills the config and secrets of a per-binding function tool', async () => {
    updateToolBinding.mockResolvedValue(functionBinding({ function_config: functionConfig() }));
    const existing = functionBinding({
      function_config: functionConfig({
        config: { retries: 5 },
        secret_hints: { api_key: 'sk-…9999' },
        missing: ['base_url'],
      }),
    });
    const { onSaved, props } = setup(existing);
    await flush();
    expect(lastDialog().querySelector('.binding-dialog__section')?.textContent).toBe('配置');
    expect(lastDialog().textContent).not.toContain('凭据');
    expect(inputNamed('api_key', lastDialog()).placeholder).toBe('sk-…9999');
    expect(inputNamed('retries', lastDialog()).value).toBe('5');
    await vi.waitFor(() => expect(errorOf('base_url')).toBe('未填写'));
    expect(lastDialog().textContent).toContain('缺配置');

    typeInto(inputNamed('base_url', lastDialog()), 'https://b.example.com');
    typeInto(inputNamed('api_key', lastDialog()), 'short');
    await flush();
    saveButton().click();
    await vi.waitFor(() => expect(errorOf('api_key')).toBe('至少 8 个字符'));
    expect(updateToolBinding).not.toHaveBeenCalled();

    typeInto(inputNamed('api_key', lastDialog()), 'sk-12345678');
    await flush();
    saveButton().click();
    await vi.waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(updateToolBinding).toHaveBeenCalledWith(AGENT_ID, existing, {
      enabled_operations: ['upper'],
      require_confirmation: false,
      config_override: {
        config: { base_url: 'https://b.example.com', retries: 5, verbose: false },
        secrets: { api_key: 'sk-12345678' },
      },
    });
    expect(props.modelValue).toBe(false);
  });

  it('stays open after adding the tool so the missing config can be filled', async () => {
    const created = functionBinding();
    createToolBinding.mockResolvedValue(created);
    updateToolBinding.mockResolvedValue(functionBinding({ function_config: functionConfig() }));
    const { onSaved, props } = setup(null);
    await vi.waitFor(() => expect(listUsableTools).toHaveBeenCalled());
    await flush();
    await choose('工具', '大写');
    await vi.waitFor(() => {
      expect(lastDialog().querySelector('.binding-operations__row')).not.toBeNull();
    });
    expect(lastDialog().querySelector('.binding-dialog__section')).toBeNull();
    lastDialog().querySelector<HTMLInputElement>('.el-checkbox__original')?.click();
    await flush();
    saveButton().click();

    await vi.waitFor(() => expect(onSaved).toHaveBeenCalledWith(created));
    expect(createToolBinding).toHaveBeenCalledWith(
      AGENT_ID,
      { tool_id: 'fn1', enabled_operations: ['upper'], require_confirmation: false },
      expect.any(String),
    );
    expect(props.modelValue).toBe(true);
    expect(lastDialog().querySelector('.el-dialog__title')?.textContent).toBe('编辑工具');
    await vi.waitFor(() => expect(errorOf('base_url')).toBe('未填写'));

    typeInto(inputNamed('base_url', lastDialog()), 'https://b.example.com');
    typeInto(inputNamed('api_key', lastDialog()), 'sk-12345678');
    await flush();
    saveButton().click();
    await vi.waitFor(() => expect(updateToolBinding).toHaveBeenCalled());
    expect(updateToolBinding.mock.calls[0]?.[1]).toBe(created);
    await vi.waitFor(() => expect(props.modelValue).toBe(false));
  });

  it('puts the issues of a rejected save on the config items', async () => {
    updateToolBinding.mockRejectedValue(
      issuesProblem('FUNCTION_CONFIG_INVALID', [
        { path: '/config_override/config/base_url', message: '不是合法的地址' },
      ]),
    );
    const { onSaved, props } = setup(functionBinding());
    await flush();
    typeInto(inputNamed('base_url', lastDialog()), 'nope');
    typeInto(inputNamed('api_key', lastDialog()), 'sk-12345678');
    await flush();
    saveButton().click();

    await vi.waitFor(() => expect(errorOf('base_url')).toBe('不是合法的地址'));
    expect(onSaved).not.toHaveBeenCalled();
    expect(props.modelValue).toBe(true);
  });
});
