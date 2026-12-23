import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getToolPackage, updatePackageConfig } from '@/api/packages';
import { updateFunctionConfig } from '@/api/toolFunctions';
import { listToolReferences, type ToolOut, updateTool } from '@/api/tools';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import {
  acceptConfirm,
  formItem,
  inputNamed,
  messageTexts,
  typeNumber,
} from '../../models/shared/fixtures';
import SettingsTab from '../detail/SettingsTab.vue';
import { reference } from '../fixtures';
import { functionConfig, issuesProblem } from '../function/functionFixtures';
import ConfigTab from './ConfigTab.vue';
import { packageTool, permissions, skillTool, toolPackage } from './packageFixtures';

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  updateTool: vi.fn(),
  listToolReferences: vi.fn(),
}));

vi.mock('@/api/toolFunctions', async (original) => ({
  ...(await original<typeof import('@/api/toolFunctions')>()),
  updateFunctionConfig: vi.fn(),
}));

vi.mock('@/api/packages', async (original) => ({
  ...(await original<typeof import('@/api/packages')>()),
  getToolPackage: vi.fn(),
  updatePackageConfig: vi.fn(),
}));

const READER = { permissions: ['tool.read'] };
const MANAGER = { permissions: ['tool.read', 'tool.manage'] };
const LIMITS = { timeout_seconds: 60, memory_mb: 256 };

function saveButton(root: HTMLElement): HTMLButtonElement | undefined {
  return findByText('保存', 'button', root) as HTMLButtonElement | undefined;
}

describe('ConfigTab', () => {
  beforeEach(() => {
    vi.mocked(updatePackageConfig).mockReset();
    vi.mocked(updateFunctionConfig).mockReset();
  });

  afterEach(unmountAll);

  it('saves the config of a package through the package endpoint', async () => {
    const saved = functionConfig({ secret_hints: { api_key: 'te…01' }, missing: [] });
    vi.mocked(updatePackageConfig).mockResolvedValue(packageTool('t1', {}, { config: saved }));
    const onChanged = vi.fn();
    const tool = packageTool('t1');
    const { root } = mount(ConfigTab, { tool, onChanged }, MANAGER);
    await flush();
    expect(root.querySelector('.config-card__title')).toBeNull();
    typeInto(inputNamed('api_key', root), 'test-secret-value-01');
    await flush();
    saveButton(root)?.click();
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(updatePackageConfig).toHaveBeenCalledWith(expect.objectContaining({ id: 't1' }), {
      config: { base_url: 'https://api.example.com', verbose: false },
      secrets: { api_key: 'test-secret-value-01' },
    });
    expect(updateFunctionConfig).not.toHaveBeenCalled();
    expect(inputNamed('api_key', root).value).toBe('');
    expect(messageTexts()).toContain('已保存');
  });

  it('marks the item the server rejects', async () => {
    vi.mocked(updatePackageConfig).mockRejectedValue(
      issuesProblem('FUNCTION_CONFIG_INVALID', [{ path: '/config/base_url', message: '不是网址' }]),
    );
    const { root } = mount(ConfigTab, { tool: packageTool('t1') }, MANAGER);
    await flush();
    typeInto(inputNamed('base_url', root), 'x');
    await flush();
    saveButton(root)?.click();
    await vi.waitFor(() => expect(root.textContent).toContain('不是网址'));
  });

  it('can save a required switch as off when it was never saved', async () => {
    const schema = {
      type: 'object',
      properties: { verify: { type: 'boolean', title: '校验证书' } },
      required: ['verify'],
    };
    const unset = functionConfig({ config_schema: schema, config: {}, missing: ['verify'] });
    const saved = functionConfig({ ...unset, config: { verify: false }, missing: [] });
    vi.mocked(updatePackageConfig).mockResolvedValue(packageTool('t1', {}, { config: saved }));
    const tool = packageTool('t1', {}, { config: unset });
    const { root, props } = mount(ConfigTab, { tool }, MANAGER);
    await vi.waitFor(() => expect(formItem(root, '校验证书')?.textContent).toContain('未填写'));
    expect(saveButton(root)?.disabled).toBe(false);

    saveButton(root)?.click();
    await vi.waitFor(() => expect(updatePackageConfig).toHaveBeenCalled());
    expect(vi.mocked(updatePackageConfig).mock.calls[0]?.[1]).toEqual({
      config: { verify: false },
      secrets: {},
    });
    props.tool = packageTool('t1', {}, { config: saved });
    await vi.waitFor(() => expect(formItem(root, '校验证书')?.textContent).not.toContain('未填写'));
    expect(saveButton(root)?.disabled).toBe(true);
  });

  it('keeps unsaved edits when the version changes, and starts new items from their defaults', async () => {
    const address = { base_url: { type: 'string', title: '服务地址' } };
    const config = { base_url: 'https://a.example.test' };
    const before = functionConfig({
      config_schema: { type: 'object', properties: address },
      config,
      missing: [],
    });
    const tool = packageTool('t1', {}, { config: before });
    const { root, props } = mount(ConfigTab, { tool }, MANAGER);
    await flush();
    typeInto(inputNamed('base_url', root), 'https://b.example.test');
    await flush();

    const verify = { type: 'boolean', title: '校验证书', default: true };
    const after = functionConfig({
      ...before,
      config_schema: { type: 'object', properties: { ...address, verify } },
    });
    props.tool = packageTool('t1', {}, { version: '1.1.0', config: after });
    await flush();
    expect(inputNamed('base_url', root).value).toBe('https://b.example.test');
    expect(root.querySelector('.el-switch')?.classList).toContain('is-checked');
  });

  it('is read-only without tool.manage, and one line when agents bring their own', async () => {
    const reader = mount(ConfigTab, { tool: packageTool('t1') }, READER);
    await flush();
    expect(inputNamed('base_url', reader.root).disabled).toBe(true);
    expect(saveButton(reader.root)).toBeUndefined();
    unmountAll();
    const extra: Partial<ToolOut> = { credential_mode: 'per_binding' };
    const { root } = mount(
      ConfigTab,
      { tool: packageTool('t1', extra, { config: null }) },
      MANAGER,
    );
    expect(root.textContent?.trim()).toBe('配置填在各智能体的绑定上');
  });
});

describe('SettingsTab for packages', () => {
  beforeEach(() => {
    vi.mocked(getToolPackage)
      .mockReset()
      .mockResolvedValue(toolPackage({ permissions: permissions({ limits: LIMITS }) }));
    vi.mocked(updateTool).mockReset();
    vi.mocked(listToolReferences).mockReset().mockResolvedValue([]);
  });

  afterEach(unmountAll);

  it('keeps the timeout within what the package declares, and has no card below', async () => {
    const tool = packageTool('t1');
    vi.mocked(updateTool).mockResolvedValue(tool);
    const { root } = mount(SettingsTab, { tool }, MANAGER);
    await flush();
    expect(root.querySelector('.config-card, .connection-card')).toBeNull();
    await typeNumber(inputNamed('timeout', root), '200');
    await flush();
    expect(inputNamed('timeout', root).value).toBe('60');
    saveButton(root)?.click();
    await vi.waitFor(() => expect(updateTool).toHaveBeenCalled());
    expect(vi.mocked(updateTool).mock.calls[0]?.[1]).toEqual({ timeout_ms: 60000 });
  });

  it('asks before moving the config of a skill to the bindings', async () => {
    const tool = skillTool('t2');
    vi.mocked(updateTool).mockResolvedValue(tool);
    vi.mocked(listToolReferences).mockResolvedValue([reference('a1'), reference('a2')]);
    const { root } = mount(SettingsTab, { tool }, MANAGER);
    await flush();
    root.querySelector<HTMLInputElement>('input[value="per_binding"]')?.click();
    await flush();
    saveButton(root)?.click();
    expect(await acceptConfirm()).toBe('绑定了它的 2 个智能体补上必填的配置之前都不能调用');
    await vi.waitFor(() => expect(updateTool).toHaveBeenCalled());
    expect(vi.mocked(updateTool).mock.calls[0]?.[1]).toEqual({ credential_mode: 'per_binding' });
  });

  it('does not ask for the package of tools made in the console', async () => {
    const own = packageTool('t3', { source: 'manual', package: null, function: null });
    mount(SettingsTab, { tool: own }, MANAGER);
    await flush();
    expect(getToolPackage).not.toHaveBeenCalled();
  });
});
