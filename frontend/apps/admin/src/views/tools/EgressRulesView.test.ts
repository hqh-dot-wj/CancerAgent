import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createEgressRule, deleteEgressRule, listEgressRules, updateEgressRule } from '@/api/tools';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import { acceptConfirm, dialog, inputNamed, typeNumber } from '../models/shared/fixtures';
import EgressRulesView from './EgressRulesView.vue';
import { rule, toolProblem } from './fixtures';

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  listEgressRules: vi.fn(),
  createEgressRule: vi.fn(),
  updateEgressRule: vi.fn(),
  deleteEgressRule: vi.fn(),
}));

const READER = { permissions: ['tool.read'] };
const MANAGER = { permissions: ['tool.read', 'tool.manage'] };

async function open(viewer = MANAGER) {
  const mounted = mount(EgressRulesView, {}, viewer);
  await flush();
  await flush();
  return mounted;
}

function rowOf(root: HTMLElement, host: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body-wrapper .el-table__row')].find(
    (row) => row.textContent?.includes(host),
  );
}

function cells(row: HTMLElement | undefined): string[] {
  return [...(row?.querySelectorAll('td') ?? [])].map((cell) => cell.textContent?.trim() ?? '');
}

function errorUnder(name: string): string {
  const item = inputNamed(name, dialog()).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

function saveButton(): HTMLButtonElement | undefined {
  return findByText('保存', 'button', dialog()) as HTMLButtonElement | undefined;
}

describe('EgressRulesView', () => {
  beforeEach(() => {
    vi.mocked(listEgressRules)
      .mockReset()
      .mockResolvedValue([
        rule('r1', { host: 'api.example.com', path_prefix: '/v1', note: '天气接口' }),
        rule('r2', { scheme: 'http', host: '*.intra.example.com', port: 8080, enabled: false }),
      ]);
    vi.mocked(createEgressRule).mockReset().mockResolvedValue(rule('r3'));
    vi.mocked(updateEgressRule).mockReset();
    vi.mocked(deleteEgressRule).mockReset().mockResolvedValue(undefined);
  });

  afterEach(unmountAll);

  it('lists every rule with its scheme, host, port, path and note', async () => {
    const root = (await open(READER)).root;

    expect(cells(rowOf(root, 'api.example.com')).slice(0, 5)).toEqual([
      'https',
      'api.example.com',
      '443',
      '/v1',
      '天气接口',
    ]);
    expect(cells(rowOf(root, '*.intra.example.com')).slice(0, 3)).toEqual([
      'http',
      '*.intra.example.com',
      '8080',
    ]);
    expect(root.textContent).toContain('共 2 条');
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('is read-only without tool.manage', async () => {
    const root = (await open(READER)).root;

    expect(findByText('新建')).toBeUndefined();
    expect(findByText('编辑', 'button', root)).toBeUndefined();
    expect(findByText('删除', 'button', root)).toBeUndefined();
    const switches = [...root.querySelectorAll('.el-switch')];
    expect(switches).toHaveLength(2);
    expect(switches.every((item) => item.classList.contains('is-disabled'))).toBe(true);
  });

  it('says there are no rules yet', async () => {
    vi.mocked(listEgressRules).mockResolvedValue([]);
    const root = (await open(READER)).root;
    expect(root.textContent).toContain('暂无规则');
  });

  it('creates a wildcard rule after listing the hosts it matches', async () => {
    const root = (await open()).root;
    findByText('新建', 'button', root.querySelector('.page-header') ?? root)?.click();
    await flush();
    expect(inputNamed('port', dialog()).placeholder).toBe('443');
    expect(saveButton()?.disabled).toBe(true);

    typeInto(inputNamed('host', dialog()), ' *.Example.com ');
    typeInto(inputNamed('path_prefix', dialog()), 'v1');
    await flush();
    const examples = dialog().querySelector('.egress-dialog__examples')?.textContent ?? '';
    expect(examples).toContain('匹配 api.example.com、www.example.com');
    expect(examples).toContain('不匹配 example.com、a.api.example.com');
    saveButton()?.click();

    await vi.waitFor(() => expect(createEgressRule).toHaveBeenCalled());
    const [body, key] = vi.mocked(createEgressRule).mock.calls[0] ?? [];
    expect(body).toEqual({
      scheme: 'https',
      host: '*.example.com',
      path_prefix: '/v1',
      note: null,
      enabled: true,
    });
    expect(key).toMatch(/^[0-9a-f]{32}$/);
    await vi.waitFor(() => expect(listEgressRules).toHaveBeenCalledTimes(2));
  });

  it('stops a wildcard that is too wide before sending it', async () => {
    const root = (await open()).root;
    findByText('新建', 'button', root.querySelector('.page-header') ?? root)?.click();
    await flush();
    typeInto(inputNamed('host', dialog()), '*.com');
    await flush();
    saveButton()?.click();

    await vi.waitFor(() => expect(errorUnder('host')).toBe('通配符后面至少要有两级'));
    expect(dialog().querySelector('.egress-dialog__examples')).toBeNull();
    expect(createEgressRule).not.toHaveBeenCalled();
  });

  it('puts a duplicate rule under the host field', async () => {
    vi.mocked(createEgressRule).mockRejectedValue(toolProblem('EGRESS_RULE_DUPLICATE', 409));
    const root = (await open()).root;
    findByText('新建', 'button', root.querySelector('.page-header') ?? root)?.click();
    await flush();
    typeInto(inputNamed('host', dialog()), 'api.example.com');
    await flush();
    saveButton()?.click();

    await vi.waitFor(() => expect(errorUnder('host')).toBe('已有相同的规则'));
  });

  it('edits only the changed fields, and resets the port to the default when cleared', async () => {
    vi.mocked(updateEgressRule).mockResolvedValue(rule('r2'));
    const root = (await open()).root;
    findByText('编辑', 'button', rowOf(root, '*.intra.example.com'))?.click();
    await flush();
    expect(inputNamed('port', dialog()).value).toBe('8080');

    await typeNumber(inputNamed('port', dialog()), '');
    typeInto(inputNamed('note', dialog()), '内网服务');
    await flush();
    saveButton()?.click();

    await vi.waitFor(() =>
      expect(updateEgressRule).toHaveBeenCalledWith(expect.objectContaining({ id: 'r2' }), {
        port: null,
        note: '内网服务',
      }),
    );
  });

  it('asks before deleting a rule', async () => {
    const root = (await open()).root;
    findByText('删除', 'button', rowOf(root, 'api.example.com'))?.click();

    expect(await acceptConfirm()).toBe('用到这个地址的 HTTP 请求节点运行时会失败');
    await vi.waitFor(() => expect(deleteEgressRule).toHaveBeenCalledWith('r1'));
    await vi.waitFor(() => expect(listEgressRules).toHaveBeenCalledTimes(2));
  });

  it('switches a rule off in place', async () => {
    vi.mocked(updateEgressRule).mockResolvedValue(
      rule('r1', { host: 'api.example.com', enabled: false }),
    );
    const root = (await open()).root;
    rowOf(root, 'api.example.com')?.querySelector<HTMLElement>('.el-switch')?.click();

    await vi.waitFor(() =>
      expect(updateEgressRule).toHaveBeenCalledWith(expect.objectContaining({ id: 'r1' }), {
        enabled: false,
      }),
    );
    await vi.waitFor(() =>
      expect(rowOf(root, 'api.example.com')?.querySelector('.el-switch')?.classList).not.toContain(
        'is-checked',
      ),
    );
  });
});
