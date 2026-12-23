import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { updateFunctionConfig } from '@/api/toolFunctions';
import { listToolReferences, updateTool } from '@/api/tools';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { acceptConfirm, inputNamed, messageTexts } from '../../models/shared/fixtures';
import SettingsTab from '../detail/SettingsTab.vue';
import { reference } from '../fixtures';
import { functionConfig, functionTool, issuesProblem } from './functionFixtures';

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  updateTool: vi.fn(),
  listToolReferences: vi.fn(),
}));

vi.mock('@/api/toolFunctions', async (original) => ({
  ...(await original<typeof import('@/api/toolFunctions')>()),
  updateFunctionConfig: vi.fn(),
}));

const READER = { permissions: ['tool.read'] };
const MANAGER = { permissions: ['tool.read', 'tool.manage'] };

type Tool = ReturnType<typeof functionTool>;

function open(tool: Tool = functionTool('fn1'), viewer = MANAGER) {
  const onChanged = vi.fn();
  const mounted = mount(SettingsTab, { tool, onChanged }, viewer);
  return { ...mounted, onChanged };
}

function card(root: HTMLElement): HTMLElement {
  return root.querySelector('.config-card') as HTMLElement;
}

function errorOf(root: HTMLElement, name: string): string {
  const item = inputNamed(name, card(root)).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

function saveButton(root: HTMLElement): HTMLButtonElement {
  return findByText('保存', 'button', card(root)) as HTMLButtonElement;
}

describe('FunctionConfigCard', () => {
  beforeEach(() => {
    vi.mocked(updateFunctionConfig).mockReset();
    vi.mocked(updateTool).mockReset();
    vi.mocked(listToolReferences).mockReset().mockResolvedValue([]);
  });

  afterEach(unmountAll);

  it('replaces the connection card with a form built from the config schema', async () => {
    const { root } = open();
    await flush();
    expect(root.querySelector('.connection-card')).toBeNull();
    const labels = [...card(root).querySelectorAll('.el-form-item__label')].map((label) =>
      label.textContent?.trim(),
    );
    expect(labels).toEqual(['服务地址', '密钥', '重试次数', '详细日志']);
    expect(inputNamed('base_url', card(root)).value).toBe('https://api.example.com');
    expect(inputNamed('api_key', card(root)).type).toBe('password');
    expect(inputNamed('retries', card(root)).placeholder).toBe('2');
    await vi.waitFor(() => expect(errorOf(root, 'api_key')).toBe('未填写'));
    expect(errorOf(root, 'base_url')).toBe('');
    expect(saveButton(root).disabled).toBe(true);
  });

  it('saves the whole config and only the secrets typed in, with the tool etag', async () => {
    const saved = functionTool('fn1', {
      etag: 'W/"fn1-2"',
      function: {
        ...functionTool('fn1').function!,
        config: functionConfig({ secret_hints: { api_key: 'sk-…5678' }, missing: [] }),
      },
    });
    vi.mocked(updateFunctionConfig).mockResolvedValue(saved);
    const { root, onChanged } = open();
    await flush();

    typeInto(inputNamed('api_key', card(root)), 'short');
    await flush();
    saveButton(root).click();
    await vi.waitFor(() => expect(errorOf(root, 'api_key')).toBe('至少 8 个字符'));
    expect(updateFunctionConfig).not.toHaveBeenCalled();

    typeInto(inputNamed('api_key', card(root)), 'sk-12345678');
    await flush();
    saveButton(root).click();
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(updateFunctionConfig).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'fn1', etag: 'W/"fn1-1"' }),
      {
        config: { base_url: 'https://api.example.com', verbose: false },
        secrets: { api_key: 'sk-12345678' },
      },
    );
    expect(messageTexts()).toContain('已保存');
    expect(inputNamed('api_key', card(root)).value).toBe('');
  });

  it('puts the issues of a rejected save on the items', async () => {
    vi.mocked(updateFunctionConfig).mockRejectedValue(
      issuesProblem('FUNCTION_CONFIG_INVALID', [
        { path: '/config/base_url', message: '不是合法的地址' },
      ]),
    );
    const { root } = open();
    await flush();
    typeInto(inputNamed('base_url', card(root)), 'nope');
    await flush();
    saveButton(root).click();
    await vi.waitFor(() => expect(errorOf(root, 'base_url')).toBe('不是合法的地址'));
    expect(messageTexts()).toContain('配置不符合配置 schema');
  });

  it('says config lives on the bindings for per-binding tools', async () => {
    const tool = functionTool('fn1', {
      credential_mode: 'per_binding',
      function: { ...functionTool('fn1').function!, config: null },
    });
    const { root } = open(tool);
    await flush();
    expect(card(root).textContent).toContain('配置填在各智能体的绑定上');
    expect(card(root).querySelector('input')).toBeNull();
  });

  it('says when there is nothing to configure, and is read-only for readers', async () => {
    const empty = functionTool('fn1', {
      function: {
        ...functionTool('fn1').function!,
        config: functionConfig({ config_schema: {}, missing: [] }),
      },
    });
    const first = open(empty);
    await flush();
    expect(card(first.root).textContent).toContain('暂无配置项');
    unmountAll();

    const { root } = open(functionTool('fn1'), READER);
    await flush();
    expect(inputNamed('base_url', card(root)).disabled).toBe(true);
    expect(findByText('保存', 'button', card(root))).toBeUndefined();
  });

  it('lets function tools move config to the bindings, naming the agents that stop working', async () => {
    vi.mocked(listToolReferences).mockResolvedValue([reference('a1'), reference('a2')]);
    vi.mocked(updateTool).mockResolvedValue(
      functionTool('fn1', { credential_mode: 'per_binding' }),
    );
    const { root, onChanged } = open();
    await flush();
    const radio = [...root.querySelectorAll<HTMLElement>('.el-radio')].find((item) =>
      item.textContent?.includes('每个智能体自带'),
    );
    const input = radio?.querySelector<HTMLInputElement>('input');
    expect(input?.disabled).toBe(false);
    input?.click();
    await flush();
    findByText('保存', 'button', root.querySelector('.tool-settings__form') ?? root)?.click();

    expect(await acceptConfirm()).toBe('绑定了它的 2 个智能体补上必填的配置之前都不能调用');
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(updateTool).toHaveBeenCalledWith(expect.objectContaining({ id: 'fn1' }), {
      credential_mode: 'per_binding',
    });
  });
});
