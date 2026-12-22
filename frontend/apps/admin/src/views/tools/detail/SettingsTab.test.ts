import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { listToolReferences, updateTool, updateToolConnection } from '@/api/tools';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import {
  acceptConfirm,
  dialog,
  inputNamed,
  messageTexts,
  typeNumber,
} from '../../models/shared/fixtures';
import { reference, tool, toolProblem } from '../fixtures';
import SettingsTab from './SettingsTab.vue';

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  updateTool: vi.fn(),
  updateToolConnection: vi.fn(),
  listToolReferences: vi.fn(),
}));

const READER = { permissions: ['tool.read'] };
const MANAGER = { permissions: ['tool.read', 'tool.manage'] };

function open(viewer = MANAGER, extra: Parameters<typeof tool>[1] = {}) {
  const onChanged = vi.fn();
  const mounted = mount(SettingsTab, { tool: tool('tl_1', extra), onChanged }, viewer);
  return { ...mounted, onChanged };
}

function saveButton(root: HTMLElement): HTMLButtonElement | undefined {
  return findByText('保存', 'button', root.querySelector('.tool-settings__form') ?? root) as
    HTMLButtonElement | undefined;
}

function errorUnder(name: string): string {
  const item = inputNamed(name).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

/** 等确认框出现，点取消 */
async function dismissConfirm(): Promise<string> {
  const box = await vi.waitFor(() => {
    const found = document.querySelector<HTMLElement>('.el-message-box');
    if (!found) {
      throw new Error('确认框还没出现');
    }
    return found;
  });
  const text = box.querySelector('.el-message-box__message')?.textContent?.trim() ?? '';
  box.querySelector<HTMLButtonElement>('.el-message-box__btns button')?.click();
  return text;
}

describe('SettingsTab', () => {
  beforeEach(() => {
    vi.mocked(updateTool).mockReset();
    vi.mocked(updateToolConnection).mockReset();
    vi.mocked(listToolReferences).mockReset().mockResolvedValue([]);
  });

  afterEach(unmountAll);

  it('saves only the changed fields, with the etag', async () => {
    vi.mocked(updateTool).mockResolvedValue(tool('tl_1', { timeout_ms: 45000 }));
    const { root, onChanged } = open();
    await flush();
    expect(inputNamed('name').value).toBe('工具 tl_1');
    expect(inputNamed('timeout').value).toBe('30');
    expect(saveButton(root)?.disabled).toBe(true);

    await typeNumber(inputNamed('timeout'), '45');
    typeInto(inputNamed('description'), '订单系统');
    await flush();
    saveButton(root)?.click();

    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(updateTool).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'tl_1', etag: 'W/"tl_1-1"' }),
      {
        description: '订单系统',
        timeout_ms: 45000,
      },
    );
    expect(messageTexts()).toContain('已保存');
  });

  it('says when someone else changed the tool first', async () => {
    vi.mocked(updateTool).mockRejectedValue(toolProblem('ETAG_MISMATCH', 412));
    const { root } = open();
    await flush();
    await typeNumber(inputNamed('max_concurrency'), '20');
    saveButton(root)?.click();

    await vi.waitFor(() => expect(messageTexts()).toContain('内容已被他人修改，请刷新'));
  });

  it('puts a duplicate name under the name field', async () => {
    vi.mocked(updateTool).mockRejectedValue(toolProblem('TOOL_NAME_DUPLICATE', 409));
    const { root } = open();
    await flush();
    typeInto(inputNamed('name'), '邮件');
    await flush();
    saveButton(root)?.click();

    await vi.waitFor(() => expect(errorUnder('name')).toBe('已有同名的工具'));
  });

  it('counts the bound agents before asking every agent for its own credentials', async () => {
    vi.mocked(listToolReferences).mockResolvedValue([
      reference('a1'),
      reference('a1', { binding_id: 'bind_2' }),
      reference('a2', { in_use: true, version: 1 }),
    ]);
    vi.mocked(updateTool).mockResolvedValue(tool('tl_1', { credential_mode: 'per_binding' }));
    const { root } = open();
    await flush();
    findByText('每个智能体自带', '.el-radio', root)?.click();
    await flush();
    saveButton(root)?.click();

    expect(await acceptConfirm()).toBe('绑定了它的 2 个智能体补上凭据之前都不能调用');
    await vi.waitFor(() =>
      expect(updateTool).toHaveBeenCalledWith(expect.anything(), {
        credential_mode: 'per_binding',
      }),
    );
  });

  it('warns that agent credentials are cleared when switching back to shared', async () => {
    const { root } = open(MANAGER, { credential_mode: 'per_binding' });
    await flush();
    findByText('所有智能体共用', '.el-radio', root)?.click();
    await flush();
    saveButton(root)?.click();

    expect(await dismissConfirm()).toBe('各智能体绑定时自带的凭据会被清掉');
    await flush();
    expect(updateTool).not.toHaveBeenCalled();
  });

  it('is read-only without tool.manage', async () => {
    const { root } = open(READER);
    await flush();

    expect(inputNamed('name').disabled).toBe(true);
    expect(saveButton(root)).toBeUndefined();
    expect(findByText('更换', 'button', root)).toBeUndefined();
  });

  it('shows the masked connection, the sync failure and the last failed call', async () => {
    const { root } = open(READER, {
      sync_status: 'failed',
      last_sync_error: '连接超时',
      last_call_error: '对方返回 500',
      last_call_error_at: '2026-12-21T08:00:00Z',
    });
    await flush();
    const card = root.querySelector('.connection-card')?.textContent ?? '';

    expect(card).toContain('https://tl_1.example.com/mcp');
    expect(card).toContain('Bearer · Bearer sk-ab…xyz');
    expect(card).toContain('demo-server 1.2.0');
    expect(card).toContain('连接失败');
    expect(card).toContain('连接超时');
    expect(card).toContain('最近一次调用失败');
    expect(card).toContain('对方返回 500');
    expect(root.querySelector('input[name="server_url"]')).toBeNull();
  });

  it('replaces the token only, keeping the address', async () => {
    vi.mocked(updateToolConnection).mockResolvedValue(tool('tl_1'));
    const { root, onChanged } = open();
    await flush();
    findByText('更换', 'button', root)?.click();
    await flush();

    expect(inputNamed('server_url', dialog()).placeholder).toBe('https://tl_1.example.com/mcp');
    expect(inputNamed('token', dialog()).placeholder).toBe('Bearer sk-ab…xyz');
    expect(inputNamed('token', dialog()).type).toBe('password');
    const save = () => findByText('保存', 'button', dialog()) as HTMLButtonElement | undefined;
    expect(save()?.disabled).toBe(true);

    typeInto(inputNamed('token', dialog()), 'sk-new');
    await flush();
    save()?.click();

    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(updateToolConnection).toHaveBeenCalledWith(expect.objectContaining({ id: 'tl_1' }), {
      auth: { kind: 'bearer', token: 'sk-new' },
    });
    expect(messageTexts()).toContain('已更换并同步');
  });

  it('keeps the dialog open with the reason when the new connection fails', async () => {
    vi.mocked(updateToolConnection).mockRejectedValue(
      toolProblem('MCP_CONNECT_FAILED', 502, '证书无效'),
    );
    const { root, onChanged } = open();
    await flush();
    findByText('更换', 'button', root)?.click();
    await flush();
    typeInto(inputNamed('server_url', dialog()), 'https://crm2.example.com/mcp');
    await flush();
    findByText('保存', 'button', dialog())?.click();

    await vi.waitFor(() =>
      expect(dialog().querySelector('[role="alert"]')?.textContent?.trim()).toBe(
        '连不上 MCP 服务：证书无效',
      ),
    );
    expect(updateToolConnection).toHaveBeenCalledWith(expect.anything(), {
      server_url: 'https://crm2.example.com/mcp',
    });
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('asks for every header value again when the headers change', async () => {
    const { root } = open(MANAGER, {
      auth: { kind: 'headers', header_names: ['X-Api-Key', 'X-Tenant'], hint: null },
    });
    await flush();
    findByText('更换', 'button', root)?.click();
    await flush();

    expect(inputNamed('header_name_0', dialog()).value).toBe('X-Api-Key');
    typeInto(inputNamed('header_value_0', dialog()), 'new-key');
    await flush();
    findByText('保存', 'button', dialog())?.click();

    await vi.waitFor(() =>
      expect(dialog().querySelector('.header-list .el-form-item__error')?.textContent?.trim()).toBe(
        '名称和值都要填写',
      ),
    );
    expect(updateToolConnection).not.toHaveBeenCalled();
  });
});
