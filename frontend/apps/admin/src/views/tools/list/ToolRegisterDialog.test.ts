import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createTool, testToolConnection } from '@/api/tools';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import { dialog, inputNamed, typeNumber } from '../../models/shared/fixtures';
import { connection, hash, preview, tool, toolProblem } from '../fixtures';
import ToolRegisterDialog from './ToolRegisterDialog.vue';

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  testToolConnection: vi.fn(),
  createTool: vi.fn(),
}));

const MANAGER = { permissions: ['tool.read', 'tool.manage'] };

function open() {
  const onRegistered = vi.fn();
  const mounted = mount(
    ToolRegisterDialog,
    {
      modelValue: true,
      onRegistered,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    MANAGER,
  );
  return { ...mounted, onRegistered };
}

function errorUnder(name: string): string {
  const item = inputNamed(name).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

function button(text: string): HTMLButtonElement | undefined {
  return findByText(text, 'button', dialog()) as HTMLButtonElement | undefined;
}

async function fillBearer(): Promise<void> {
  typeInto(inputNamed('name'), ' 客户系统 ');
  typeInto(inputNamed('server_url'), 'https://crm.example.com/mcp');
  findByText('Bearer', '.el-radio', dialog())?.click();
  await flush();
  typeInto(inputNamed('token'), 'sk-secret');
  await flush();
}

async function connect(): Promise<void> {
  button('连接')?.click();
  await vi.waitFor(() => expect(dialog().querySelector('.operation-pick')).not.toBeNull());
}

function pickRow(name: string): HTMLElement | undefined {
  return [...dialog().querySelectorAll<HTMLElement>('.operation-pick .el-table__row')].find(
    (row) => row.querySelector('code')?.textContent === name,
  );
}

describe('ToolRegisterDialog', () => {
  beforeEach(() => {
    vi.mocked(testToolConnection)
      .mockReset()
      .mockResolvedValue(
        connection([
          preview('search_orders', { side_effect: false }),
          preview('create_order', { definition_hash: hash('c') }),
          preview('delete_order', { definition_hash: hash('d') }),
        ]),
      );
    vi.mocked(createTool).mockReset().mockResolvedValue(tool('tl_1'));
  });

  afterEach(unmountAll);

  it('connects once, then registers the chosen operations with their side effects', async () => {
    const { props, onRegistered } = open();
    await flush();
    expect(button('连接')?.disabled).toBe(true);
    await fillBearer();
    await typeNumber(inputNamed('timeout'), '45');
    await connect();

    expect(testToolConnection).toHaveBeenCalledWith(
      { server_url: 'https://crm.example.com/mcp', auth: { kind: 'bearer', token: 'sk-secret' } },
      expect.any(AbortSignal),
    );
    expect(dialog().textContent).toContain('Demo 1.2.0');
    expect(dialog().textContent).toContain('2026-07-28');
    expect(probeTableColumns().failures).toEqual([]);
    expect(dialog().querySelector('.tool-register__hint')?.textContent?.trim()).toBe(
      '调用这些操作前不再询问用户',
    );

    pickRow('delete_order')?.querySelector<HTMLInputElement>('.el-checkbox__original')?.click();
    pickRow('create_order')?.querySelector<HTMLElement>('.el-switch')?.click();
    await flush();
    button('注册')?.click();

    await vi.waitFor(() => expect(onRegistered).toHaveBeenCalled());
    const [body, key] = vi.mocked(createTool).mock.calls[0] ?? [];
    expect(body).toEqual({
      name: '客户系统',
      description: null,
      server_url: 'https://crm.example.com/mcp',
      auth: { kind: 'bearer', token: 'sk-secret' },
      credential_mode: 'shared',
      timeout_ms: 45000,
      operations: [
        { name: 'search_orders', definition_hash: hash('a'), enabled: true, side_effect: false },
        { name: 'create_order', definition_hash: hash('c'), enabled: true, side_effect: false },
        { name: 'delete_order', definition_hash: hash('d'), enabled: false, side_effect: true },
      ],
    });
    expect(key).toMatch(/^[0-9a-f]{32}$/);
    expect(props.modelValue).toBe(false);
  });

  it('shows why the connection failed below the button and stays on the first step', async () => {
    vi.mocked(testToolConnection).mockRejectedValueOnce(
      toolProblem('MCP_CONNECT_FAILED', 502, '对方返回 401'),
    );
    open();
    await flush();
    await fillBearer();
    button('连接')?.click();

    await vi.waitFor(() =>
      expect(dialog().querySelector('[role="alert"]')?.textContent?.trim()).toBe(
        '连不上 MCP 服务：对方返回 401',
      ),
    );
    expect(dialog().querySelector('.operation-pick')).toBeNull();
    expect(button('注册')).toBeUndefined();
  });

  it('checks the address and the auth headers before connecting', async () => {
    open();
    await flush();
    typeInto(inputNamed('name'), '客户系统');
    typeInto(inputNamed('server_url'), 'ftp://crm.example.com');
    findByText('请求头', '.el-radio', dialog())?.click();
    await flush();
    typeInto(inputNamed('header_name_0'), 'Proxy-Authorization');
    typeInto(inputNamed('header_value_0'), 'secret');
    await flush();
    button('连接')?.click();

    // 表单项的错误延迟 100ms 才显示
    await vi.waitFor(() => expect(errorUnder('server_url')).toBe('地址不合法'));
    expect(dialog().querySelector('.header-list .el-form-item__error')?.textContent?.trim()).toBe(
      '不能使用的请求头：Proxy-Authorization',
    );
    expect(testToolConnection).not.toHaveBeenCalled();
  });

  it('only lets authenticated tools ask each agent for its own credentials', async () => {
    open();
    await flush();
    const perBinding = findByText('每个智能体自带', '.el-radio', dialog());
    expect(perBinding?.classList.contains('is-disabled')).toBe(true);

    findByText('Bearer', '.el-radio', dialog())?.click();
    await flush();
    perBinding?.click();
    await flush();
    expect(perBinding?.classList.contains('is-checked')).toBe(true);

    findByText('无', '.el-radio', dialog())?.click();
    await flush();
    expect(findByText('所有智能体共用', '.el-radio', dialog())?.classList).toContain('is-checked');
  });

  it('needs a new connection after the address changes, and keeps the choices otherwise', async () => {
    open();
    await flush();
    await fillBearer();
    await connect();
    pickRow('delete_order')?.querySelector<HTMLInputElement>('.el-checkbox__original')?.click();
    await flush();

    button('上一步')?.click();
    await flush();
    expect(button('下一步')).toBeDefined();
    typeInto(inputNamed('server_url'), 'https://crm2.example.com/mcp');
    await flush();
    expect(button('下一步')).toBeUndefined();
    await connect();

    expect(testToolConnection).toHaveBeenCalledTimes(2);
    const deleteBox = pickRow('delete_order')?.querySelector('.el-checkbox');
    expect(deleteBox?.classList.contains('is-checked')).toBe(false);
  });

  it('puts a duplicate name back under the name field, and retries with the same key', async () => {
    vi.mocked(createTool)
      .mockRejectedValueOnce(toolProblem('MCP_CONNECT_FAILED', 502, '连接超时'))
      .mockRejectedValueOnce(toolProblem('TOOL_NAME_DUPLICATE', 409));
    open();
    await flush();
    await fillBearer();
    await connect();

    button('注册')?.click();
    await vi.waitFor(() =>
      expect(
        dialog().querySelector('.tool-register__footer [role="alert"]')?.textContent,
      ).toContain('连不上 MCP 服务：连接超时'),
    );
    button('注册')?.click();
    await vi.waitFor(() => expect(errorUnder('name')).toBe('已有同名的工具'));

    expect(dialog().querySelector('.operation-pick')).toBeNull();
    const keys = vi.mocked(createTool).mock.calls.map(([, key]) => key);
    expect(keys).toHaveLength(2);
    expect(keys[0]).toBe(keys[1]);
  });
});
