import { ProblemDetailError } from '@agent-platform/api-client';
import { formatDateTime } from '@agent-platform/shared';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, ref } from 'vue';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import {
  listMigrations,
  type MigrationOut,
  type MigrationStatus,
  startMigration,
  switchMigration,
} from '@/api/knowledgeSpaces';
import type { EmbeddingSpaceOut } from '@/api/modelHub';
import { provideModelCatalog } from '@/components/model';
import type { CursorPage } from '@/composables/useCursorList';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import { type KnowledgeTab, type KnowledgeTabProps, provideActiveTab } from '../tabs';
import SpacesTab from './SpacesTab.vue';

vi.mock('@/api/knowledgeSpaces', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeSpaces')>()),
  listMigrations: vi.fn(),
  startMigration: vi.fn(),
  switchMigration: vi.fn(),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn().mockResolvedValue([]),
  listRoutes: vi.fn().mockResolvedValue([]),
  listEmbeddingSpaces: vi.fn().mockResolvedValue([
    { id: 1, name: '旧空间', dims: 1024, vector_type: 'vector' },
    { id: 2, name: '新空间', dims: 1536, vector_type: 'halfvec' },
    { id: 3, name: '备用空间', dims: 768, vector_type: 'vector' },
  ] as EmbeddingSpaceOut[]),
}));

const OWNER = ['view', 'use', 'edit', 'grant', 'transfer', 'delete'];
const MODEL_READER = { permissions: ['model.read'] };
const POLL_MS = 5000;
const RETIRE_AFTER = '2026-12-28T08:00:00Z';

// 详情页的角色：提供模型目录和当前页签
const activeTab = ref<KnowledgeTab | undefined>('spaces');
const Host = defineComponent({
  name: 'SpacesTabHost',
  inheritAttrs: false,
  setup(_, { attrs }) {
    provideModelCatalog();
    provideActiveTab(activeTab);
    return () => h(SpacesTab, attrs as unknown as KnowledgeTabProps);
  },
});

function kb(extra: Partial<KnowledgeBaseOut> = {}): KnowledgeBaseOut {
  return {
    id: 'kb1',
    name: '制度',
    status: 'active',
    my_actions: OWNER,
    space_id: 1,
    pending_space_id: null,
    previous_space_id: null,
    ...extra,
  } as KnowledgeBaseOut;
}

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
    created_at: '2026-12-20T08:00:00Z',
    ...extra,
  } as MigrationOut;
}

function page(...items: MigrationOut[]): CursorPage<MigrationOut> {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

function setup(base: KnowledgeBaseOut = kb(), viewer = MODEL_READER) {
  const onChanged = vi.fn();
  const mounted = mount(Host, { kb: base, onChanged }, viewer);
  return { ...mounted, onChanged };
}

function headers(): string[] {
  return [...document.querySelectorAll('.el-table__header th')].map(
    (cell) => cell.textContent?.trim() ?? '',
  );
}

function cells(): string[] {
  const row = document.querySelector('.el-table__body tr');
  return [...(row?.querySelectorAll('td') ?? [])].map((cell) => cell.textContent?.trim() ?? '');
}

function startButton(): HTMLButtonElement | undefined {
  return findByText(
    '换向量模型',
    'button',
    document.querySelector('.spaces-tab__bar') ?? document,
  ) as HTMLButtonElement | undefined;
}

/** 每项读数「名称 值」 */
function readouts(): string[] {
  return [...document.querySelectorAll('.spaces-tab__readout')].map((item) =>
    [...item.children].map((part) => part.textContent?.replace(/\s+/g, ' ').trim()).join(' '),
  );
}

function setVisibility(state: DocumentVisibilityState): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('SpacesTab', () => {
  beforeEach(() => {
    activeTab.value = 'spaces';
    vi.mocked(listMigrations).mockReset().mockResolvedValue(page());
    vi.mocked(startMigration).mockReset();
    vi.mocked(switchMigration).mockReset();
  });

  afterEach(() => {
    unmountAll();
    vi.useRealTimers();
    setVisibility('visible');
  });

  it('shows the current space, and the kept space with when it will be retired', async () => {
    vi.mocked(listMigrations).mockResolvedValue(
      page(migration('switched', { retire_after: RETIRE_AFTER })),
    );
    setup(kb({ space_id: 2, previous_space_id: 1 }));
    await flush();

    expect(listMigrations).toHaveBeenCalledWith('kb1', undefined);
    expect(readouts()).toEqual([
      '当前空间 新空间',
      `上一个空间 旧空间 · 保留至 ${formatDateTime(RETIRE_AFTER)}`,
    ]);
  });

  it('shows only the current space when nothing is kept', async () => {
    setup();
    await flush();
    expect(readouts()).toEqual(['当前空间 旧空间']);
    expect(document.querySelector('.el-table__empty-text')?.textContent).toContain(
      '暂无换模型记录',
    );
  });

  it('renders every column, also for rows with missing fields', async () => {
    vi.mocked(listMigrations).mockResolvedValue(
      page(migration('backfilling', { done_chunks: 300, sweep_round: 2 })),
    );
    setup();
    await flush();

    expect(headers()).toEqual(['发起时间', '从 → 到', '状态', '进度', '评测', '操作']);
    expect(cells().slice(0, 5)).toEqual([
      formatDateTime('2026-12-20T08:00:00Z'),
      '旧空间 → 新空间',
      '回填中',
      expect.stringMatching(/300 \/ 1000\s*第 2 轮补扫/),
      '—',
    ]);
    expect(probeTableColumns()).toEqual({ probed: 6, failures: [] });
  });

  it('gives viewers neither the start button nor the actions column', async () => {
    vi.mocked(listMigrations).mockResolvedValue(page(migration('ready')));
    setup(kb({ my_actions: ['view', 'use'] }));
    await flush();

    expect(startButton()).toBeUndefined();
    expect(headers()).not.toContain('操作');
    expect(findByText('切换')).toBeUndefined();
  });

  it('hides the start button without model.read (no spaces to pick), but keeps row actions', async () => {
    vi.mocked(listMigrations).mockResolvedValue(page(migration('ready')));
    setup(kb(), { permissions: [] });
    await flush();

    expect(startButton()).toBeUndefined();
    expect(findByText('切换')).toBeDefined();
  });

  it('disables the start button while this page shows an open migration', async () => {
    vi.mocked(listMigrations).mockResolvedValue(page(migration('failed')));
    setup();
    await flush();
    expect(startButton()?.disabled).toBe(true);
  });

  it('disables the start button while the knowledge base still holds a target or kept space', async () => {
    vi.mocked(listMigrations).mockResolvedValue(page(migration('canceled')));
    const { props } = setup(kb({ pending_space_id: 2 }));
    await flush();
    expect(startButton()?.disabled).toBe(true);

    props.kb = kb({ previous_space_id: 2 });
    await flush();
    expect(startButton()?.disabled).toBe(true);

    props.kb = kb();
    await flush();
    expect(startButton()?.disabled).toBe(false);
  });

  it('starts a model change into another space after confirming the cost', async () => {
    vi.mocked(listMigrations).mockResolvedValue(page(migration('retired')));
    vi.mocked(startMigration).mockResolvedValue(migration('preparing', { id: 'm2' }));
    const { onChanged } = setup();
    await flush();

    expect(startButton()?.disabled).toBe(false);
    startButton()?.click();
    await flush();
    const dialog = document.querySelector('.el-dialog') as HTMLElement;
    dialog.querySelector<HTMLElement>('.el-select__wrapper')?.click();
    await flush();
    const options = [...document.querySelectorAll<HTMLElement>('.el-select-dropdown__item')];
    expect(options.map((item) => item.textContent?.trim())).toEqual([
      '新空间 · 1536 · halfvec',
      '备用空间 · 768 · vector',
    ]);
    options[0]?.click();
    dialog.querySelector<HTMLElement>('.el-switch')?.click();
    await flush();

    findByText('开始', 'button', dialog)?.click();
    await vi.waitFor(() => expect(document.querySelector('.el-message-box')).not.toBeNull());
    const box = document.querySelector('.el-message-box') as HTMLElement;
    expect(box.querySelector('.el-message-box__message')?.textContent?.trim()).toBe(
      '会把全部分块用新模型重新向量化，产生模型调用费用',
    );
    findByText('开始', 'button', box)?.click();

    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(startMigration).toHaveBeenCalledWith('kb1', { target_space_id: 2, auto_switch: true });
    await vi.waitFor(() => expect(listMigrations).toHaveBeenCalledTimes(2));
  });

  it('shows why a start was refused inside the dialog', async () => {
    vi.mocked(startMigration).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: '',
        status: 409,
        code: 'SPACE_MIGRATION_ACTIVE',
      }),
    );
    setup();
    await flush();

    startButton()?.click();
    await flush();
    const dialog = document.querySelector('.el-dialog') as HTMLElement;
    dialog.querySelector<HTMLElement>('.el-select__wrapper')?.click();
    await flush();
    document.querySelector<HTMLElement>('.el-select-dropdown__item')?.click();
    await flush();
    findByText('开始', 'button', dialog)?.click();
    await vi.waitFor(() => expect(document.querySelector('.el-message-box')).not.toBeNull());
    findByText('开始', 'button', document.querySelector('.el-message-box') as HTMLElement)?.click();

    await vi.waitFor(() => expect(dialog.textContent).toContain('已有未结束的换模型任务'));
  });
});

describe('SpacesTab polling', () => {
  beforeEach(() => {
    // 只换掉轮询用的 setInterval：flush 和 vi.waitFor 仍用真的 setTimeout
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    activeTab.value = 'spaces';
    vi.mocked(listMigrations).mockReset();
  });

  afterEach(() => {
    unmountAll();
    vi.useRealTimers();
    setVisibility('visible');
  });

  async function tick(): Promise<void> {
    vi.advanceTimersByTime(POLL_MS);
    await flush();
  }

  it('refreshes every 5 seconds while running, emits changed on status changes, then stops', async () => {
    vi.mocked(listMigrations)
      .mockResolvedValueOnce(page(migration('backfilling', { done_chunks: 100 })))
      .mockResolvedValueOnce(page(migration('backfilling', { done_chunks: 600 })))
      .mockResolvedValueOnce(page(migration('verifying')))
      .mockResolvedValue(page(migration('ready')));
    const { onChanged } = setup();
    await flush();
    expect(listMigrations).toHaveBeenCalledTimes(1);

    await tick();
    expect(listMigrations).toHaveBeenCalledTimes(2);
    expect(onChanged).not.toHaveBeenCalled();

    await tick();
    expect(onChanged).toHaveBeenCalledTimes(1);
    await tick();
    expect(listMigrations).toHaveBeenCalledTimes(4);
    expect(onChanged).toHaveBeenCalledTimes(2);

    // 到了可切换，在等人操作：不再刷新
    await tick();
    await tick();
    expect(listMigrations).toHaveBeenCalledTimes(4);
  });

  it('does not poll while another tab or the browser tab is in front', async () => {
    vi.mocked(listMigrations).mockResolvedValue(page(migration('backfilling')));
    setup();
    await flush();

    activeTab.value = 'documents';
    await flush();
    await tick();
    expect(listMigrations).toHaveBeenCalledTimes(1);

    activeTab.value = 'spaces';
    await flush();
    await tick();
    expect(listMigrations).toHaveBeenCalledTimes(2);

    setVisibility('hidden');
    await tick();
    expect(listMigrations).toHaveBeenCalledTimes(2);
  });

  it('does not poll when nothing is running', async () => {
    vi.mocked(listMigrations).mockResolvedValue(page(migration('switched')));
    setup();
    await flush();
    await tick();
    expect(listMigrations).toHaveBeenCalledTimes(1);
  });
});

describe('SpacesTab force switch', () => {
  beforeEach(() => {
    activeTab.value = 'spaces';
    vi.mocked(listMigrations).mockReset();
    vi.mocked(switchMigration).mockReset().mockResolvedValue(migration('switched'));
  });

  afterEach(unmountAll);

  const failed = {
    metrics: {
      max_drop: 0.02,
      old: { recall_at_5: 0.8, mrr: 0.7 },
      new: { recall_at_5: 0.7, mrr: 0.6 },
    },
  };

  async function submitReason(reason: string, metricsShown: string): Promise<void> {
    await vi.waitFor(() =>
      expect(document.querySelector('textarea[name="force_reason"]')).not.toBeNull(),
    );
    // 框里列出新旧指标（取本页最新的那一行）
    await vi.waitFor(() =>
      expect(document.querySelector('.el-dialog .migration-eval')?.textContent).toContain(
        metricsShown,
      ),
    );
    typeInto(
      document.querySelector('textarea[name="force_reason"]') as HTMLTextAreaElement,
      reason,
    );
    await flush();
    findByText('强制切换', 'button', document.querySelector('.el-dialog') as HTMLElement)?.click();
  }

  it('asks for a reason up front when the evaluation did not pass', async () => {
    vi.mocked(listMigrations)
      .mockResolvedValueOnce(page(migration('ready', { eval_passed: false, eval_report: failed })))
      .mockResolvedValue(page(migration('switched')));
    const { onChanged } = setup();
    await flush();

    findByText('切换', 'button', document.querySelector('.el-table') as HTMLElement)?.click();
    await submitReason('新模型更便宜', '0.600');

    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(switchMigration).toHaveBeenCalledTimes(1);
    expect(switchMigration).toHaveBeenCalledWith('kb1', 'm1', '新模型更便宜');
  });

  it('asks for a reason when the backend answers 409 EVAL_FORCE_REASON_REQUIRED', async () => {
    vi.mocked(switchMigration).mockRejectedValueOnce(
      new ProblemDetailError({
        type: 'about:blank',
        title: '',
        status: 409,
        code: 'EVAL_FORCE_REASON_REQUIRED',
      }),
    );
    vi.mocked(listMigrations)
      .mockResolvedValueOnce(page(migration('ready', { eval_passed: true })))
      .mockResolvedValueOnce(page(migration('ready', { eval_passed: false, eval_report: failed })))
      .mockResolvedValue(page(migration('switched')));
    const { onChanged } = setup();
    await flush();

    findByText('切换', 'button', document.querySelector('.el-table') as HTMLElement)?.click();
    await vi.waitFor(() => expect(document.querySelector('.el-message-box')).not.toBeNull());
    findByText('切换', 'button', document.querySelector('.el-message-box') as HTMLElement)?.click();
    // 发起切换时这一行还没有指标；框里出现的是 409 之后重新加载的那一行
    await submitReason('新模型更便宜', '0.600');

    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(switchMigration).toHaveBeenNthCalledWith(1, 'kb1', 'm1');
    expect(switchMigration).toHaveBeenNthCalledWith(2, 'kb1', 'm1', '新模型更便宜');
  });
});
