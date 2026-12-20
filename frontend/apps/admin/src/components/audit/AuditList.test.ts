import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AuditLogOut } from '@/api/audit';
import { mount as mountWith, probeTableColumns, unmountAll } from '@/testing';
import AuditList from './AuditList.vue';
import type { AuditFixedFilters } from './format';

const log: AuditLogOut = {
  id: 'l1',
  at: '2026-12-20T02:03:04Z',
  actor_id: 'u1',
  actor_type: 'user',
  actor_name: '张三',
  action: 'iam.grant.set',
  category: 'iam',
  outcome: 'denied',
  error_code: 'LEVEL_NOT_GRANTABLE',
  resource_type: 'knowledge_base',
  resource_id: 'kb1',
  resource_name: '制度库',
  summary: { level: 4 },
  ip: '10.0.0.8',
  user_agent: 'Mozilla/5.0',
  request_id: 'req-1',
  trace_id: 'trace-1',
};

function page(items: AuditLogOut[]): Response {
  const body = { items, next_cursor: null, has_more: false, total: items.length };
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  });
}

function csv(): Response {
  return new Response('\ufeffid\n', {
    status: 200,
    headers: { 'content-type': 'text/csv', 'content-disposition': 'attachment; filename="a.csv"' },
  });
}

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>;

function mount(fixed?: AuditFixedFilters, permissions = ['audit.log.read']): HTMLElement {
  return mountWith(AuditList, { fixed }, { permissions }).root;
}

function urls(): string[] {
  return fetchMock.mock.calls.map(([input]) => String(input));
}

describe('AuditList', () => {
  beforeEach(() => {
    fetchMock = vi.fn<typeof fetch>(async (input) =>
      String(input).includes('/export') ? csv() : page([log]),
    );
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    unmountAll();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('loads the first page and shows readable columns', async () => {
    const el = mount();
    await vi.waitFor(() => expect(el.textContent).toContain('制度库'));

    expect(urls()).toEqual(['/api/admin/v1/audit/logs']);
    const text = el.textContent ?? '';
    expect(text).toContain('张三');
    expect(text).toContain('设置授权');
    expect(text).toContain('知识库');
    expect(text).toContain('拒绝');
    expect(text).toContain('10.0.0.8');
    expect(text).toContain('共 1 条');
  });

  it('renders every column for a row without fields', async () => {
    const el = mount();
    await vi.waitFor(() => expect(el.textContent).toContain('制度库'));

    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('always sends the fixed filters and hides their controls', async () => {
    const el = mount({ resource_type: 'agent', resource_id: 'a1', actor: 'u9' });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());

    expect(urls()[0]).toBe('/api/admin/v1/audit/logs?actor=u9&resource_type=agent&resource_id=a1');
    expect(el.querySelector('input[placeholder="操作人"]')).toBeNull();
    expect(el.textContent).not.toContain('资源类型');
    expect(el.textContent).toContain('类别');
  });

  it('filters by actor on Enter and goes back to the first page', async () => {
    const el = mount();
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));

    const input = el.querySelector<HTMLInputElement>('input[placeholder="操作人"]');
    expect(input).not.toBeNull();
    if (input) {
      input.value = '李四';
      input.dispatchEvent(new Event('input'));
      input.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter' }));
    }
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(urls()[1]).toBe('/api/admin/v1/audit/logs?actor=%E6%9D%8E%E5%9B%9B');
  });

  it('shows the export button only with audit.log.export', async () => {
    const el = mount();
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const labels = [...el.querySelectorAll('button')].map((button) => button.textContent?.trim());
    expect(labels).not.toContain('导出');
  });

  it('exports with the current filters and saves the file', async () => {
    const createObjectURL = vi.fn(() => 'blob:x');
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    const el = mount({ resource_type: 'tool', resource_id: 't1' }, [
      'audit.log.read',
      'audit.log.export',
    ]);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());

    const button = [...el.querySelectorAll('button')].find((b) => b.textContent?.includes('导出'));
    button?.click();
    await vi.waitFor(() => expect(click).toHaveBeenCalledTimes(1));

    const exportCall = fetchMock.mock.calls.find(([input]) => String(input).includes('/export'));
    expect(String(exportCall?.[0])).toBe(
      '/api/admin/v1/audit/logs/export?resource_type=tool&resource_id=t1',
    );
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect((click.mock.contexts[0] as HTMLAnchorElement).download).toBe('a.csv');
  });

  it('shows the error when the export fails', async () => {
    fetchMock.mockImplementation(async (input) =>
      String(input).includes('/export')
        ? new Response(
            JSON.stringify({ type: 'about:blank', title: '导出失败了', status: 500, code: 'X' }),
            { status: 500, headers: { 'content-type': 'application/problem+json' } },
          )
        : page([]),
    );
    const el = mount(undefined, ['audit.log.read', 'audit.log.export']);
    await vi.waitFor(() => expect(el.textContent).toContain('暂无日志'));

    const button = [...el.querySelectorAll('button')].find((b) => b.textContent?.includes('导出'));
    button?.click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('导出失败了'));
  });
});
