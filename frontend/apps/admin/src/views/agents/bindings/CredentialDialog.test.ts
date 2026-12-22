import { formatDateTime } from '@agent-platform/shared';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import {
  acceptConfirm,
  AGENT_ID,
  agentTools,
  httpCredential,
  inputNamed,
  lastDialog,
  messageTexts,
  problem,
  withTools,
} from './bindingsTesting';
import CredentialDialog from './CredentialDialog.vue';

const listHttpCredentials = vi.fn();
const createHttpCredential = vi.fn();
const updateHttpCredential = vi.fn();
const deleteHttpCredential = vi.fn();

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  listHttpCredentials: (...args: unknown[]) => listHttpCredentials(...args),
  createHttpCredential: (...args: unknown[]) => createHttpCredential(...args),
  updateHttpCredential: (...args: unknown[]) => updateHttpCredential(...args),
  deleteHttpCredential: (...args: unknown[]) => deleteHttpCredential(...args),
  listToolBindings: vi.fn().mockResolvedValue([]),
}));

const BAD_REQUEST = 400;
const BEARER = httpCredential('c1', { name: '订单接口' });
const HEADER = httpCredential('c2', {
  name: '短信',
  kind: 'header',
  header_name: 'X-Api-Key',
  allowed_origin: 'https://sms.example.com:443',
  hint: 'X-Api-Key: ab…yz',
});

function setup(canEdit = true) {
  const tools = agentTools(canEdit);
  const mounted = mount(withTools(CredentialDialog, tools), { modelValue: true });
  return { ...mounted, tools };
}

/** 管理弹窗（第一个打开的）；还没渲染时为 body */
function manager(): ParentNode {
  return document.querySelector<HTMLElement>('.el-dialog') ?? document.body;
}

function tableRows(): HTMLElement[] {
  return [...manager().querySelectorAll<HTMLElement>('.el-table__body tr.el-table__row')];
}

function rows(): string[][] {
  return tableRows().map((row) =>
    [...row.querySelectorAll('td .cell')].map((cell) => cell.textContent?.trim() ?? ''),
  );
}

function rowOf(name: string): string[] | undefined {
  return rows().find((row) => row[0] === name);
}

function rowButton(name: string, label: string): HTMLButtonElement | undefined {
  const row = tableRows().find(
    (item) => item.querySelector('td .cell')?.textContent?.trim() === name,
  );
  return row ? (findByText(label, 'button', row) as HTMLButtonElement | undefined) : undefined;
}

function saveButton(): HTMLButtonElement {
  return findByText('保存', 'button', lastDialog()) as HTMLButtonElement;
}

function chooseKind(label: string): void {
  const item = [...lastDialog().querySelectorAll('.el-radio-button')].find(
    (element) => element.textContent?.trim() === label,
  );
  item?.querySelector('input')?.click();
}

/** 等列表回来，点工具栏或某一行上的按钮，等表单弹窗出来 */
async function openForm(label: string, name?: string): Promise<void> {
  const button = await vi.waitFor(() => {
    const found = name ? rowButton(name, label) : findByText(label, 'button', manager());
    expect(found).toBeDefined();
    return found as HTMLButtonElement;
  });
  button.click();
  await vi.waitFor(() => {
    expect(document.querySelectorAll('.el-dialog')).toHaveLength(2);
  });
}

describe('CredentialDialog', () => {
  beforeEach(() => {
    listHttpCredentials.mockResolvedValue([HEADER, BEARER]);
    deleteHttpCredential.mockResolvedValue(undefined);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('lists name, kind, origin, hint and update time', async () => {
    setup();
    await vi.waitFor(() => {
      expect(rows()).toHaveLength(2);
    });
    expect(listHttpCredentials).toHaveBeenCalledWith(AGENT_ID, expect.any(AbortSignal));
    expect(rowOf('短信')?.slice(0, 5)).toEqual([
      '短信',
      '自定义请求头',
      'https://sms.example.com:443',
      'X-Api-Key: ab…yz',
      formatDateTime(HEADER.updated_at),
    ]);
    expect(rowOf('订单接口')?.slice(0, 2)).toEqual(['订单接口', 'Bearer 令牌']);
  });

  it('creates a bearer credential', async () => {
    const created = httpCredential('c3', { name: '物流' });
    createHttpCredential.mockResolvedValue(created);
    setup();
    await vi.waitFor(() => {
      expect(rows()).toHaveLength(2);
    });
    await openForm('新建凭据');
    expect(saveButton().disabled).toBe(true);
    typeInto(inputNamed('name', lastDialog()), '物流');
    typeInto(inputNamed('allowed_origin', lastDialog()), 'https://api.example.com');
    const token = inputNamed('token', lastDialog());
    expect(token.type).toBe('password');
    typeInto(token, 'sk-1');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(rows()).toHaveLength(3);
    });
    expect(createHttpCredential).toHaveBeenCalledWith(
      AGENT_ID,
      {
        name: '物流',
        allowed_origin: 'https://api.example.com',
        kind: 'bearer',
        secret: { token: 'sk-1' },
      },
      expect.any(String),
    );
  });

  it('a header credential needs the header name', async () => {
    createHttpCredential.mockResolvedValue(httpCredential('c3'));
    setup();
    await openForm('新建凭据');
    chooseKind('自定义请求头');
    await flush();
    typeInto(inputNamed('name', lastDialog()), '短信2');
    typeInto(inputNamed('allowed_origin', lastDialog()), 'https://sms.example.com');
    typeInto(inputNamed('value', lastDialog()), 'v-1');
    await flush();
    expect(saveButton().disabled).toBe(true);
    typeInto(inputNamed('header_name', lastDialog()), 'X-Api-Key');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(createHttpCredential).toHaveBeenCalled();
    });
    expect(createHttpCredential.mock.calls[0]?.[1]).toEqual({
      name: '短信2',
      allowed_origin: 'https://sms.example.com',
      kind: 'header',
      header_name: 'X-Api-Key',
      secret: { value: 'v-1' },
    });
  });

  it('checks the origin and shows a duplicate name under the name', async () => {
    createHttpCredential.mockRejectedValue(problem('HTTP_CREDENTIAL_NAME_DUPLICATE'));
    setup();
    await openForm('新建凭据');
    typeInto(inputNamed('name', lastDialog()), '订单接口');
    typeInto(inputNamed('allowed_origin', lastDialog()), 'https://api.example.com/v1');
    typeInto(inputNamed('token', lastDialog()), 'sk-1');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(lastDialog().textContent).toContain('格式不对');
    });
    expect(createHttpCredential).not.toHaveBeenCalled();
    typeInto(inputNamed('allowed_origin', lastDialog()), 'https://api.example.com');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(lastDialog().textContent).toContain('这个智能体里已有同名的凭据');
    });
  });

  it('edits the name without the secret', async () => {
    const edited = { ...BEARER, name: '订单' };
    updateHttpCredential.mockResolvedValue(edited);
    setup();
    await openForm('编辑', '订单接口');
    expect(lastDialog().querySelector('.el-dialog__title')?.textContent).toBe('编辑凭据');
    expect(inputNamed('name', lastDialog()).value).toBe('订单接口');
    expect(inputNamed('token', lastDialog())).toBeNull();
    expect(
      [...lastDialog().querySelectorAll<HTMLInputElement>('.el-radio-button input')].every(
        (input) => input.disabled,
      ),
    ).toBe(true);
    expect(saveButton().disabled).toBe(true);
    typeInto(inputNamed('name', lastDialog()), '订单');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(rowOf('订单')).toBeDefined();
    });
    expect(updateHttpCredential).toHaveBeenCalledWith(AGENT_ID, BEARER, { name: '订单' });
  });

  it('moving the origin asks for the secret again', async () => {
    updateHttpCredential.mockRejectedValueOnce(problem('CREDENTIAL_SECRET_REQUIRED', BAD_REQUEST));
    updateHttpCredential.mockResolvedValue(BEARER);
    setup();
    await openForm('编辑', '订单接口');
    typeInto(inputNamed('allowed_origin', lastDialog()), 'https://API.example.com/');
    await flush();
    expect(inputNamed('token', lastDialog())).toBeNull();
    typeInto(inputNamed('name', lastDialog()), '订单');
    typeInto(inputNamed('allowed_origin', lastDialog()), 'https://b.example.com');
    await flush();
    const token = inputNamed('token', lastDialog());
    expect(token.closest('.el-form-item')?.classList.contains('is-required')).toBe(true);
    expect(saveButton().disabled).toBe(true);
    typeInto(token, 'sk-3');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(token.closest('.el-form-item')?.textContent).toContain('改目标源时要重填密钥');
    });
    expect(updateHttpCredential).toHaveBeenCalledWith(AGENT_ID, BEARER, {
      name: '订单',
      allowed_origin: 'https://b.example.com',
      secret: { token: 'sk-3' },
    });
  });

  it('rotates only the secret', async () => {
    updateHttpCredential.mockResolvedValue(BEARER);
    setup();
    await vi.waitFor(() => {
      expect(rows()).toHaveLength(2);
    });
    await openForm('更换密钥', '订单接口');
    expect(inputNamed('name', lastDialog())).toBeNull();
    typeInto(inputNamed('token', lastDialog()), 'sk-2');
    await flush();
    saveButton().click();
    await vi.waitFor(() => {
      expect(updateHttpCredential).toHaveBeenCalledWith(AGENT_ID, BEARER, {
        secret: { token: 'sk-2' },
      });
    });
  });

  it('deletes after confirming and explains a credential still in use', async () => {
    setup();
    await vi.waitFor(() => {
      expect(rows()).toHaveLength(2);
    });
    rowButton('短信', '删除')?.click();
    expect(await acceptConfirm()).toBe('删除后无法恢复，用到它的 HTTP 请求节点要重新选择凭据。');
    await vi.waitFor(() => {
      expect(rows()).toHaveLength(1);
    });
    expect(deleteHttpCredential).toHaveBeenCalledWith(AGENT_ID, 'c2');
    deleteHttpCredential.mockRejectedValue(problem('CREDENTIAL_IN_USE'));
    rowButton('订单接口', '删除')?.click();
    await acceptConfirm();
    await vi.waitFor(() => {
      expect(messageTexts()).toContain('智能体的线上版本还在用这个凭据');
    });
    expect(rows()).toHaveLength(1);
  });

  it('viewers without edit only see the list', async () => {
    setup(false);
    await vi.waitFor(() => {
      expect(rows()).toHaveLength(2);
    });
    expect(findByText('新建凭据', 'button', manager())).toBeUndefined();
    expect(rowButton('短信', '删除')).toBeUndefined();
    expect(rowOf('短信')).toHaveLength(5);
  });
});
