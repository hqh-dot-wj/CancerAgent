import { formatDateTime } from '@agent-platform/shared';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, ref } from 'vue';
import { resolveUserNames } from '@/api/directory';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import {
  getMigration,
  listMigrations,
  type MigrationOut,
  type MigrationStatus,
} from '@/api/knowledgeSpaces';
import type { EmbeddingSpaceOut } from '@/api/modelHub';
import { provideModelCatalog } from '@/components/model';
import type { CursorPage } from '@/composables/useCursorList';
import { resetUserNames } from '@/composables/useUserNames';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { type KnowledgeTab, type KnowledgeTabProps, provideActiveTab } from '../tabs';
import SpacesTab from './SpacesTab.vue';

vi.mock('@/api/knowledgeSpaces', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeSpaces')>()),
  listMigrations: vi.fn(),
  getMigration: vi.fn(),
}));

vi.mock('@/api/directory', async (original) => ({
  ...(await original<typeof import('@/api/directory')>()),
  resolveUserNames: vi.fn(),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn().mockResolvedValue([]),
  listRoutes: vi.fn().mockResolvedValue([]),
  listEmbeddingSpaces: vi.fn().mockResolvedValue([
    { id: 1, name: '旧空间', dims: 1024, vector_type: 'vector' },
    { id: 2, name: '新空间', dims: 1536, vector_type: 'halfvec' },
  ] as EmbeddingSpaceOut[]),
}));

const OWNER = ['view', 'use', 'edit', 'grant', 'transfer', 'delete'];
const UPDATED_AT = '2026-12-20T09:00:00Z';
const SWITCHED_AT = '2026-12-20T10:00:00Z';

const Host = defineComponent({
  name: 'MigrationDetailHost',
  inheritAttrs: false,
  setup(_, { attrs }) {
    provideModelCatalog();
    provideActiveTab(ref<KnowledgeTab | undefined>('spaces'));
    return () => h(SpacesTab, attrs as unknown as KnowledgeTabProps);
  },
});

const KB = {
  id: 'kb1',
  name: '制度',
  status: 'active',
  my_actions: OWNER,
  space_id: 1,
  pending_space_id: null,
  previous_space_id: null,
} as KnowledgeBaseOut;

function migration(status: MigrationStatus, extra: Partial<MigrationOut> = {}): MigrationOut {
  return {
    id: 'm1',
    kb_id: 'kb1',
    from_space_id: 1,
    to_space_id: 2,
    status,
    auto_switch: false,
    sweep_round: 0,
    total_chunks: 1000,
    done_chunks: 1000,
    eval_report: null,
    eval_passed: null,
    error_code: null,
    error_detail: null,
    retire_after: null,
    force_reason: null,
    created_by: 'u-me',
    switched_by: null,
    switched_at: null,
    finished_at: null,
    rate_per_minute: null,
    eta_seconds: null,
    cost_cny: null,
    created_at: '2026-12-20T08:00:00Z',
    updated_at: UPDATED_AT,
    ...extra,
  } as MigrationOut;
}

function page(...items: MigrationOut[]): CursorPage<MigrationOut> {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

async function setup(...items: MigrationOut[]) {
  vi.mocked(listMigrations).mockResolvedValue(page(...items));
  const mounted = mount(Host, { kb: KB }, { permissions: ['model.read'] });
  await flush();
  return mounted;
}

function progressFacts(scope: ParentNode = document): string[][] {
  return [...scope.querySelectorAll('.migration-progress__facts')].map((facts) =>
    [...facts.children].map((span) => span.textContent?.trim() ?? ''),
  );
}

/** 每行「名称 值」 */
function rows(selector: string, scope: ParentNode = document): string[] {
  return [...scope.querySelectorAll(selector)].map((row) =>
    [...row.children].map((part) => part.textContent?.replace(/\s+/g, ' ').trim()).join(' '),
  );
}

function tableRow(index = 0): HTMLElement {
  return document.querySelectorAll<HTMLElement>('.el-table__body tr')[index] as HTMLElement;
}

describe('SpacesTab progress and details', () => {
  beforeEach(() => {
    resetUserNames();
    vi.mocked(resolveUserNames)
      .mockReset()
      .mockResolvedValue([{ id: 'u2', display_name: '王五', username: 'wang', status: 'active' }]);
    vi.mocked(listMigrations).mockReset();
    vi.mocked(getMigration).mockReset();
  });

  afterEach(unmountAll);

  it('shows the rate, the time left and the cost while backfilling', async () => {
    await setup(
      migration('backfilling', {
        done_chunks: 1200,
        total_chunks: 5000,
        rate_per_minute: 300.4,
        eta_seconds: 780,
        cost_cny: 0.42,
      }),
      migration('backfilling', { id: 'm2', rate_per_minute: 12, eta_seconds: 3900 }),
      migration('backfilling', { id: 'm3', rate_per_minute: 900, eta_seconds: 30 }),
    );
    const [first, hours, soon] = progressFacts();
    expect(first).toEqual(['已完成 1200 / 5000', '每分钟 300 块', '预计剩余约 13 分钟', '¥0.42']);
    expect(hours).toContain('预计剩余约 1 小时 5 分钟');
    expect(soon).toContain('预计剩余不到 1 分钟');
    expect(probeTableColumns()).toEqual({ probed: 6, failures: [] });
  });

  it('drops the rate and time left once backfilling is over, keeping small costs readable', async () => {
    await setup(migration('verifying', { rate_per_minute: 300, eta_seconds: 0, cost_cny: 0.0042 }));
    expect(progressFacts()).toEqual([['已完成 1000 / 1000', '¥0.0042']]);
  });

  it('compares vector recall too and counts the cases the new space was evaluated on', async () => {
    await setup(
      migration('ready', {
        eval_passed: true,
        eval_report: {
          metrics: {
            max_drop: 0.02,
            old: { recall_at_5: 0.8, mrr: 0.7, vector_recall_at_5: 0.6, case_count: 20 },
            new: {
              recall_at_5: 0.79,
              mrr: 0.7,
              vector_recall_at_5: 0.65,
              case_count: 20,
              evaluated_count: 18,
            },
          },
        },
      }),
    );
    expect(rows('.migration-eval__row')).toEqual([
      'Recall@5 0.800 → 0.790',
      'MRR 0.700 → 0.700',
      '向量路 Recall@5 0.600 → 0.650',
      '评测用例 18 / 20',
    ]);
  });

  it('opens a row with the latest copy from getMigration, with names and times', async () => {
    const row = migration('switched', {
      auto_switch: true,
      created_by: 'u2',
      switched_by: 'u-me',
      switched_at: SWITCHED_AT,
      force_reason: '新模型更便宜',
    });
    vi.mocked(getMigration).mockResolvedValue({ ...row, cost_cny: 1.5 });
    await setup(row);

    tableRow().querySelector<HTMLElement>('td')?.click();
    const drawer = await vi.waitFor(() => {
      const found = document.querySelector('.el-drawer') as HTMLElement;
      expect(found.textContent).toContain('¥1.50');
      return found;
    });
    expect(getMigration).toHaveBeenCalledWith('kb1', 'm1', expect.any(AbortSignal));
    expect(drawer.querySelector('.migration-drawer__title')?.textContent).toBe('旧空间 → 新空间');
    await vi.waitFor(() =>
      expect(rows('.migration-drawer__fact', drawer)).toContain('发起人 王五'),
    );
    expect(rows('.migration-drawer__fact', drawer)).toEqual([
      '自动切换 是',
      '发起人 王五',
      `发起时间 ${formatDateTime('2026-12-20T08:00:00Z')}`,
      '切换人 我',
      `切换时间 ${formatDateTime(SWITCHED_AT)}`,
      '强制切换理由 新模型更便宜',
    ]);
  });

  it('keeps the newer row from polling over an older fetched copy', async () => {
    const row = migration('backfilling', { done_chunks: 600, updated_at: '2026-12-20T09:05:00Z' });
    vi.mocked(getMigration).mockResolvedValue(migration('backfilling', { done_chunks: 100 }));
    await setup(row);
    tableRow().querySelector<HTMLElement>('td')?.click();
    await vi.waitFor(() => expect(getMigration).toHaveBeenCalledTimes(1));
    await flush();
    const drawer = document.querySelector('.el-drawer') as HTMLElement;
    expect(progressFacts(drawer)[0]?.[0]).toBe('已完成 600 / 1000');
  });

  it('does not open the details when a row action is clicked', async () => {
    await setup(migration('switched'));
    findByText('回滚', 'button', tableRow())?.click();
    await vi.waitFor(() => expect(document.querySelector('.el-message-box')).not.toBeNull());
    expect(getMigration).not.toHaveBeenCalled();
    expect(document.querySelector('.migration-drawer')).toBeNull();
  });
});
