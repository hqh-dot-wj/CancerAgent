import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ToolBindingOut } from '@/api/toolBindings';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { functionConfig } from '@/views/tools/function/functionFixtures';
import { choose } from '@/workflow/controls/nodeTesting';
import BindingDialog from './BindingDialog.vue';
import {
  AGENT_ID,
  binding,
  bindingOperation,
  inputNamed,
  lastDialog,
  messageTexts,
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

const SKILL_TOOL = {
  id: 'sk1',
  name: '作品发布',
  type: 'skill' as const,
  status: 'enabled' as const,
  credential_mode: 'per_binding' as const,
  auth_kind: 'none' as const,
  auth_header_names: [],
};
const PUBLISH = toolOperation('publish', { description: '发布一条作品', side_effect: true });
const CHECK = toolOperation('check_video', { description: '检查视频' });

function skillBinding(extra: Partial<ToolBindingOut> = {}): ToolBindingOut {
  const scripts = [
    bindingOperation('check_video', { function_name: 'run_skill_script' }),
    bindingOperation('publish', { function_name: 'run_skill_script', side_effect: true }),
  ];
  return binding('b1', {
    tool: SKILL_TOOL,
    operations: scripts,
    function_config: functionConfig({ missing: [] }),
    ...extra,
  });
}

function setup(existing: ToolBindingOut | null = null) {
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

async function pickSkill(): Promise<void> {
  await vi.waitFor(() => expect(listUsableTools).toHaveBeenCalled());
  await flush();
  await choose('工具', '作品发布');
  await vi.waitFor(() => expect(listToolOperations).toHaveBeenCalled());
  await flush();
}

/** 列出的脚本：[名字, 说明, 标签…] */
function scripts(): string[][] {
  return [...lastDialog().querySelectorAll('.binding-scripts__row')].map((row) => [
    row.querySelector('.binding-scripts__name')?.textContent?.trim() ?? '',
    row.querySelector('.binding-scripts__description')?.textContent?.trim() ?? '',
    ...[...row.querySelectorAll('.el-tag')].map((tag) => tag.textContent?.trim() ?? ''),
  ]);
}

function saveButton(): HTMLButtonElement {
  return findByText('保存', 'button', lastDialog()) as HTMLButtonElement;
}

describe('BindingDialog with skills', () => {
  beforeEach(() => {
    listUsableTools.mockResolvedValue({ items: [usableTool('sk1', SKILL_TOOL)], nextCursor: null });
    listToolOperations.mockResolvedValue([CHECK, PUBLISH]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('binds the whole skill: scripts are listed, none is picked', async () => {
    createToolBinding.mockResolvedValue(skillBinding());
    const { onSaved, props } = setup();
    await pickSkill();

    expect(scripts()).toEqual([
      ['check_video', '检查视频'],
      ['publish', '发布一条作品', '有副作用', '需确认'],
    ]);
    expect(lastDialog().querySelector('.binding-operations')).toBeNull();
    expect(lastDialog().textContent).not.toContain('凭据');
    saveButton().click();

    await vi.waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(createToolBinding).toHaveBeenCalledWith(
      AGENT_ID,
      { tool_id: 'sk1', enabled_operations: [], require_confirmation: false },
      expect.any(String),
    );
    expect(props.modelValue).toBe(false);
  });

  it('binds a skill without scripts', async () => {
    listToolOperations.mockResolvedValue([]);
    createToolBinding.mockResolvedValue(skillBinding({ operations: [] }));
    const { onSaved } = setup();
    await pickSkill();

    expect(lastDialog().textContent).toContain('暂无脚本');
    expect(saveButton().disabled).toBe(false);
    saveButton().click();
    await vi.waitFor(() => expect(onSaved).toHaveBeenCalled());
  });

  it('edits the config on the binding and leaves the scripts out of the request', async () => {
    updateToolBinding.mockResolvedValue(skillBinding());
    const existing = skillBinding({
      function_config: functionConfig({
        secret_hints: { api_key: 'te…01' },
        missing: [],
      }),
    });
    const { onSaved } = setup(existing);
    await flush();
    expect(lastDialog().textContent).not.toContain('run_skill_script');
    typeInto(inputNamed('api_key', lastDialog()), 'test-secret-value-01');
    await flush();
    saveButton().click();

    await vi.waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(updateToolBinding).toHaveBeenCalledWith(AGENT_ID, existing, {
      require_confirmation: false,
      config_override: {
        config: { base_url: 'https://api.example.com', verbose: false },
        secrets: { api_key: 'test-secret-value-01' },
      },
    });
  });

  it('falls back to the scripts on the binding when the tool is disabled', async () => {
    listToolOperations.mockResolvedValue([]);
    setup(skillBinding({ tool: { ...SKILL_TOOL, status: 'disabled' } }));
    await flush();

    expect(scripts()).toEqual([
      ['check_video', ''],
      ['publish', '', '有副作用', '需确认'],
    ]);
  });

  it('says why the scripts could not be listed, and saves only after a retry', async () => {
    listToolOperations.mockRejectedValueOnce(problem('EXECUTOR_UNAVAILABLE', 503));
    setup();
    await pickSkill();
    expect(lastDialog().textContent).toContain('执行服务暂时不可用');
    expect(lastDialog().textContent).not.toContain('暂无脚本');
    expect(saveButton().disabled).toBe(true);

    findByText('重试', 'button', lastDialog())?.click();
    await flush();
    expect(scripts().map(([name]) => name)).toEqual(['check_video', 'publish']);
    expect(saveButton().disabled).toBe(false);
  });

  it('keeps the scripts of an existing binding when they cannot be listed', async () => {
    listToolOperations.mockRejectedValue(problem('EXECUTOR_UNAVAILABLE', 503));
    setup(skillBinding());
    await flush();
    expect(scripts().map(([name]) => name)).toEqual(['check_video', 'publish']);
    expect(messageTexts()).toEqual(['执行服务暂时不可用']);
    expect(saveButton().disabled).toBe(false);
  });

  it('explains that other tools need at least one operation', async () => {
    createToolBinding.mockRejectedValue(problem('TOOL_OPERATIONS_REQUIRED', 400));
    setup();
    await pickSkill();
    saveButton().click();

    await vi.waitFor(() => expect(lastDialog().textContent).toContain('至少选一个操作'));
  });
});
