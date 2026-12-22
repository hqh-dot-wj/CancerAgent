import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resolveUserNames } from '@/api/directory';
import { listModels, listProviders } from '@/api/modelHub';
import {
  getUsageGroups,
  getUsageSummary,
  getUsageTrend,
  listUsageRecords,
  type UsageGroupsOut,
  type UsageGroupsQuery,
} from '@/api/modelHubUsage';
import { resetUserNames } from '@/composables/useUserNames';
import { flush, ME_ID, mount, probeTableColumns, unmountAll } from '@/testing';
import { messageTexts, model, pickOption, problem, provider } from '../shared/fixtures';
import {
  chooseRadio,
  firstCells,
  groupRow,
  groupsOut,
  page,
  radioTexts,
  record,
  summaryOut,
  tableRows,
  totals,
  trendOut,
  trendPoint,
} from './usageFixtures';
import { buildUsageFilters, defaultFilterValues } from './usageQuery';
import UsageView from './UsageView.vue';

vi.mock('@/api/modelHubUsage', async (original) => ({
  ...(await original<typeof import('@/api/modelHubUsage')>()),
  getUsageSummary: vi.fn(),
  getUsageGroups: vi.fn(),
  getUsageTrend: vi.fn(),
  listUsageRecords: vi.fn(),
}));

vi.mock('@/api/directory', async (original) => ({
  ...(await original<typeof import('@/api/directory')>()),
  resolveUserNames: vi.fn(),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn(),
  listProviders: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };

const GROUPS: Partial<Record<string, UsageGroupsOut>> = {
  model: groupsOut(
    'model',
    [groupRow('m1', { label: '通义千问', calls: 9, cost_cny: 1.5 }), groupRow(null)],
    totals({ calls: 3 }),
  ),
  provider: groupsOut('provider', [groupRow('prv_1', { label: '百炼' })]),
  route: groupsOut('route', [groupRow('@chat', { label: '@chat' })]),
  purpose: groupsOut('purpose', [groupRow('hit_test'), groupRow(null)]),
  user: groupsOut('user', [groupRow(ME_ID), groupRow('u-2'), groupRow(null)]),
};

function groupsFor(query: UsageGroupsQuery): Promise<UsageGroupsOut> {
  return Promise.resolve(GROUPS[query.group_by] ?? groupsOut(query.group_by, []));
}

function groupTable(): HTMLElement | null {
  return document.querySelector('.usage-groups__table');
}

function dimensionGroup(): HTMLElement | null {
  return document.querySelector('.usage-groups__dimension');
}

function readouts(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.usage-readouts__item')].map((item) =>
    [...item.children].map((part) => part.textContent?.trim() ?? '').join(' '),
  );
}

function lastQuery(fn: (...args: never[]) => unknown): Record<string, unknown> {
  return (vi.mocked(fn).mock.lastCall?.[0] ?? {}) as Record<string, unknown>;
}

function tagTexts(): string[] {
  return [...document.querySelectorAll('.usage-filters__tag')].map(
    (tag) => tag.textContent?.trim() ?? '',
  );
}

describe('UsageView', () => {
  beforeEach(() => {
    resetUserNames();
    vi.mocked(resolveUserNames)
      .mockReset()
      .mockResolvedValue([{ id: 'u-2', display_name: '李四', username: 'lisi', status: 'active' }]);
    vi.mocked(getUsageSummary)
      .mockReset()
      .mockResolvedValue(
        summaryOut({
          calls: 1234,
          failed_calls: 25,
          input_tokens: 50000,
          output_tokens: 8000,
          cost_cny: 12.5,
          p95_latency_ms: 820.4,
        }),
      );
    vi.mocked(getUsageTrend)
      .mockReset()
      .mockResolvedValue(
        trendOut([
          trendPoint('2026-12-19T16:00:00Z', { calls: 4 }),
          trendPoint('2026-12-20T16:00:00Z', { calls: 0 }),
          trendPoint('2026-12-21T16:00:00Z', { calls: 7 }),
        ]),
      );
    vi.mocked(getUsageGroups).mockReset().mockImplementation(groupsFor);
    vi.mocked(listUsageRecords)
      .mockReset()
      .mockResolvedValue(
        page([
          record('r1', {
            user_id: ME_ID,
            kb_id: 'kb-1',
            kb_name: '产品手册',
            input_tokens: 1200,
            output_tokens: 80,
          }),
          record('r2', {
            user_id: 'u-2',
            kb_id: 'kb-gone',
            kb_name: null,
            purpose: null,
            status: 'error',
            error_code: 'UPSTREAM_GONE',
          }),
        ]),
      );
    vi.mocked(listModels)
      .mockReset()
      .mockResolvedValue([model('m1', { display_name: '通义千问' })]);
    vi.mocked(listProviders)
      .mockReset()
      .mockResolvedValue([provider('prv_1', { name: '百炼' })]);
  });

  afterEach(unmountAll);

  it('shows readouts, the trend and both tables to a manager', async () => {
    const { root } = mount(UsageView, {}, MANAGER);
    await flush();

    expect(root.querySelector('h1')?.textContent).toBe('用量');
    expect(readouts(root)).toEqual([
      '调用次数 1,234',
      '失败率 2%',
      '输入 Token 50,000',
      '输出 Token 8,000',
      '费用（元） 12.50',
      'P95 延迟 820 ms',
    ]);
    expect(root.querySelectorAll('.trend-chart__bar')).toHaveLength(3);
    expect([...root.querySelectorAll('h2')].map((title) => title.textContent)).toEqual([
      '汇总',
      '明细',
    ]);
    expect(radioTexts(dimensionGroup())).toEqual([
      '模型',
      '供应商',
      '路由',
      '用途',
      '知识库',
      '用户',
      '凭据',
    ]);
    expect(root.querySelector('.usage-filters__provider')).not.toBeNull();
    expect(listProviders).toHaveBeenCalled();
    expect(firstCells(groupTable())).toEqual(['通义千问', '未标注', '其他']);

    const records = tableRows(root.querySelector('.cursor-table'));
    expect(records).toHaveLength(2);
    expect(records[0]?.textContent).toContain('通义千问');
    expect(records[0]?.textContent).toContain('命中测试');
    expect(records[0]?.textContent).toContain('我');
    expect(records[0]?.textContent).toContain('1,200 / 80');
    expect(records[0]?.textContent).toContain('成功');
    expect(records[1]?.textContent).toContain('未标注');
    expect(records[1]?.textContent).toContain('失败');
    expect(root.textContent).toContain('共 2 条');
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('hides manager-only dimensions, the provider filter and records from a reader', async () => {
    const { root } = mount(UsageView, {}, READER);
    await flush();

    expect(radioTexts(dimensionGroup())).toEqual(['模型', '供应商', '路由', '用途']);
    expect(root.querySelector('.usage-filters__provider')).toBeNull();
    expect(root.querySelector('.cursor-table')).toBeNull();
    expect(root.querySelector('h2')).toBeNull();
    expect(listProviders).not.toHaveBeenCalled();
    expect(listUsageRecords).not.toHaveBeenCalled();
    expect(vi.mocked(getUsageGroups).mock.calls.map(([query]) => query.group_by)).toEqual([
      'model',
    ]);
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('queries the last 7 days by day in the browser time zone', async () => {
    mount(UsageView, {}, MANAGER);
    await flush();

    const { since, until } = buildUsageFilters(defaultFilterValues());
    expect(lastQuery(getUsageSummary)).toEqual({ since, until });
    expect(lastQuery(getUsageTrend)).toEqual({
      since,
      until,
      granularity: 'day',
      tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
    });
    expect(lastQuery(listUsageRecords)).toEqual({ since, until, cursor: undefined });
  });

  it('sends the status and purpose filters to every query', async () => {
    const { root } = mount(UsageView, {}, MANAGER);
    await flush();

    await pickOption(root.querySelector('.usage-filters__status'), '失败');
    await pickOption(root.querySelector('.usage-filters__purpose'), '未标注');
    await vi.waitFor(() => expect(lastQuery(getUsageSummary).purpose).toBe('none'));
    for (const fn of [getUsageSummary, getUsageTrend, getUsageGroups, listUsageRecords]) {
      expect(lastQuery(fn)).toMatchObject({ status: 'error', purpose: 'none' });
    }
  });

  it('adds a clicked summary row to the filters', async () => {
    const { root } = mount(UsageView, {}, MANAGER);
    await flush();

    tableRows(groupTable())[0]?.click();
    await vi.waitFor(() => expect(lastQuery(getUsageSummary).model_id).toBe('m1'));
    expect(lastQuery(listUsageRecords).model_id).toBe('m1');
    expect(root.querySelector('.usage-filters__model')?.textContent).toContain('通义千问');

    await chooseRadio(dimensionGroup(), '路由');
    expect(lastQuery(getUsageGroups)).toMatchObject({ group_by: 'route', model_id: 'm1' });
    await vi.waitFor(() => expect(firstCells(groupTable())).toEqual(['@chat']));
    tableRows(groupTable())[0]?.click();
    await vi.waitFor(() => expect(lastQuery(getUsageSummary).requested_target).toBe('@chat'));
    expect(tagTexts()).toEqual(['路由：@chat']);

    document.querySelector<HTMLElement>('.usage-filters__tag .el-tag__close')?.click();
    await vi.waitFor(() => expect(lastQuery(getUsageSummary).requested_target).toBeUndefined());
    expect(tagTexts()).toEqual([]);
  });

  it('names knowledge bases and other users in the detail table', async () => {
    const { root } = mount(UsageView, {}, MANAGER);
    await flush();

    const rowText = (index: number): string =>
      tableRows(root.querySelector('.cursor-table'))[index]?.textContent ?? '';
    expect(rowText(0)).toContain('产品手册');
    await vi.waitFor(() => expect(rowText(1)).toContain('李四'));
    expect(rowText(1)).toContain('kb-gone');
    expect(resolveUserNames).toHaveBeenCalledWith(['u-2']);
  });

  it('names users as me or by name and skips rows without a value', async () => {
    mount(UsageView, {}, MANAGER);
    await flush();
    await chooseRadio(dimensionGroup(), '用户');
    await vi.waitFor(() => expect(firstCells(groupTable())).toEqual(['我', '李四', '未标注']));

    const calls = vi.mocked(getUsageSummary).mock.calls.length;
    tableRows(groupTable())[2]?.click();
    await flush();
    expect(getUsageSummary).toHaveBeenCalledTimes(calls);

    tableRows(groupTable())[0]?.click();
    await vi.waitFor(() => expect(lastQuery(getUsageSummary).user_id).toBe(ME_ID));
    expect(tagTexts()).toEqual(['用户：我']);
  });

  it('filters by an unlabeled purpose from the summary table', async () => {
    const { root } = mount(UsageView, {}, MANAGER);
    await flush();
    await chooseRadio(dimensionGroup(), '用途');
    await vi.waitFor(() => expect(firstCells(groupTable())).toEqual(['命中测试', '未标注']));

    tableRows(groupTable())[1]?.click();
    await vi.waitFor(() => expect(lastQuery(getUsageSummary).purpose).toBe('none'));
    expect(root.querySelector('.usage-filters__purpose')?.textContent).toContain('未标注');
    expect(tagTexts()).toEqual([]);
  });

  it('shows a provider row picked by a reader as a tag', async () => {
    mount(UsageView, {}, READER);
    await flush();
    await chooseRadio(dimensionGroup(), '供应商');
    await vi.waitFor(() => expect(firstCells(groupTable())).toEqual(['百炼']));

    tableRows(groupTable())[0]?.click();
    await vi.waitFor(() => expect(lastQuery(getUsageSummary).provider_id).toBe('prv_1'));
    expect(tagTexts()).toEqual(['供应商：百炼']);
  });

  it.each([
    ['MODEL_USAGE_RANGE_INVALID', '开始时间要早于结束时间'],
    ['MODEL_USAGE_RANGE_TOO_LARGE', '时间范围过长：最多 92 天，按小时统计最多 7 天'],
    ['MODEL_USAGE_TZ_INVALID', '时区无效'],
  ])('explains %s once', async (code, text) => {
    vi.mocked(getUsageSummary).mockRejectedValue(problem(code));
    vi.mocked(getUsageTrend).mockRejectedValue(problem(code));
    vi.mocked(getUsageGroups).mockRejectedValue(problem(code));
    const { root } = mount(UsageView, {}, MANAGER);

    await vi.waitFor(() => expect(messageTexts()).toEqual([text]));
    expect(readouts(root)[0]).toBe('调用次数 —');
    expect(groupTable()?.textContent).toContain('加载失败');
  });

  it('shows the failure reason of a failed record on hover', async () => {
    vi.mocked(listUsageRecords).mockResolvedValue(
      page([record('r3', { status: 'error', error_code: 'MODEL_USAGE_TZ_INVALID' })]),
    );
    const { root } = mount(UsageView, {}, MANAGER);
    await flush();

    const tag = root.querySelector('.usage-record-status.is-explained');
    expect(tag?.textContent?.trim()).toBe('失败');
    tag?.dispatchEvent(new MouseEvent('mouseenter'));
    await vi.waitFor(() =>
      expect(document.querySelector('.usage-record-status__reason')?.textContent).toBe('时区无效'),
    );
  });

  it('says there are no calls when nothing was called', async () => {
    vi.mocked(getUsageSummary).mockResolvedValue(summaryOut());
    vi.mocked(getUsageTrend).mockResolvedValue(
      trendOut([trendPoint('2026-12-20T16:00:00Z'), trendPoint('2026-12-21T16:00:00Z')]),
    );
    vi.mocked(getUsageGroups).mockResolvedValue(groupsOut('model', []));
    vi.mocked(listUsageRecords).mockResolvedValue(page([]));
    const { root } = mount(UsageView, {}, MANAGER);
    await flush();

    expect(root.querySelector('.usage-trend')?.textContent).toContain('暂无调用');
    expect(root.querySelector('.trend-chart__bar')).toBeNull();
    expect(groupTable()?.textContent).toContain('暂无调用');
    expect(root.querySelector('.cursor-table')?.textContent).toContain('暂无调用');
    expect(readouts(root)[1]).toBe('失败率 —');
  });
});
