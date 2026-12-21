import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  cancelMigration,
  type MigrationOut,
  type MigrationStatus,
  retireMigration,
  retryMigration,
  rollbackMigration,
  switchMigration,
} from '@/api/knowledgeSpaces';
import type { EmbeddingSpaceOut } from '@/api/modelHub';
import { findByText, flush, mount, unmountAll } from '@/testing';
import MigrationActions from './MigrationActions.vue';

vi.mock('@/api/knowledgeSpaces', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeSpaces')>()),
  switchMigration: vi.fn(),
  rollbackMigration: vi.fn(),
  retireMigration: vi.fn(),
  retryMigration: vi.fn(),
  cancelMigration: vi.fn(),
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

const READER = { permissions: ['model.read'] };

function migration(status: MigrationStatus, extra: Partial<MigrationOut> = {}): MigrationOut {
  return {
    id: 'm1',
    kb_id: 'kb1',
    from_space_id: 1,
    to_space_id: 2,
    status,
    eval_passed: true,
    eval_report: null,
    ...extra,
  } as MigrationOut;
}

function problem(status: number, code: string): ProblemDetailError {
  return new ProblemDetailError({ type: 'about:blank', title: '', status, code });
}

function setup(row: MigrationOut) {
  const onForce = vi.fn();
  const onActed = vi.fn();
  const { root } = mount(
    MigrationActions,
    { kbId: 'kb1', migration: row, onForce, onActed },
    READER,
  );
  return { root, onForce, onActed };
}

function buttons(root: HTMLElement): string[] {
  return [...root.querySelectorAll('button')].map((button) => button.textContent?.trim() ?? '');
}

async function confirmBox(): Promise<HTMLElement> {
  await vi.waitFor(() => expect(document.querySelector('.el-message-box')).not.toBeNull());
  return document.querySelector('.el-message-box') as HTMLElement;
}

function boxMessage(box: HTMLElement): string {
  return box.querySelector('.el-message-box__message')?.textContent?.trim() ?? '';
}

/** 点行里的按钮，在确认框里核对说明并确认（确认按钮默认同按钮文字） */
async function confirmAction(root: HTMLElement, label: string, confirmText = label) {
  findByText(label, 'button', root)?.click();
  const box = await confirmBox();
  const message = boxMessage(box);
  findByText(confirmText, 'button', box)?.click();
  await flush();
  return message;
}

function toasts(): string {
  return [...document.querySelectorAll('.el-message')].map((el) => el.textContent).join('|');
}

describe('MigrationActions', () => {
  beforeEach(() => {
    vi.mocked(switchMigration).mockReset().mockResolvedValue(migration('switched'));
    vi.mocked(rollbackMigration).mockReset().mockResolvedValue(migration('rolled_back'));
    vi.mocked(retireMigration).mockReset().mockResolvedValue(migration('retired'));
    vi.mocked(retryMigration).mockReset().mockResolvedValue(migration('backfilling'));
    vi.mocked(cancelMigration).mockReset().mockResolvedValue(migration('canceled'));
  });

  afterEach(unmountAll);

  it.each<[MigrationStatus, string[]]>([
    ['preparing', ['取消']],
    ['backfilling', ['取消']],
    ['verifying', ['取消']],
    ['ready', ['切换', '取消']],
    ['switched', ['回滚', '退役']],
    ['rolled_back', ['退役']],
    ['failed', ['重试', '取消']],
    ['retired', []],
    ['canceled', []],
  ])('shows the actions allowed in %s', async (status, labels) => {
    const { root } = setup(migration(status));
    await flush();
    expect(buttons(root)).toEqual(labels);
  });

  it('switches after confirming which space retrieval moves to', async () => {
    const { root, onActed, onForce } = setup(migration('ready'));
    await flush();

    expect(await confirmAction(root, '切换')).toBe('检索将改用「新空间」的向量');
    expect(switchMigration).toHaveBeenCalledWith('kb1', 'm1');
    expect(onActed).toHaveBeenCalledTimes(1);
    expect(onForce).not.toHaveBeenCalled();
    expect(toasts()).toContain('已切换');
  });

  it('asks for a reason right away when the evaluation did not pass', async () => {
    const row = migration('ready', { eval_passed: false });
    const { root, onForce } = setup(row);
    await flush();

    findByText('切换', 'button', root)?.click();
    await flush();
    expect(onForce).toHaveBeenCalledWith(row);
    expect(document.querySelector('.el-message-box')).toBeNull();
    expect(switchMigration).not.toHaveBeenCalled();
  });

  it('asks for a reason when the backend says the evaluation now fails (409)', async () => {
    vi.mocked(switchMigration).mockRejectedValue(problem(409, 'EVAL_FORCE_REASON_REQUIRED'));
    const row = migration('ready');
    const { root, onForce, onActed } = setup(row);
    await flush();

    await confirmAction(root, '切换');
    await vi.waitFor(() => expect(onForce).toHaveBeenCalledWith(row));
    expect(onActed).toHaveBeenCalledTimes(1);
    expect(toasts()).not.toContain('评测未达标');
  });

  it('shows other switch failures and still reloads (the migration may be back to backfilling)', async () => {
    vi.mocked(switchMigration).mockRejectedValue(problem(409, 'SPACE_MIGRATION_INCOMPLETE'));
    const { root, onForce, onActed } = setup(migration('ready'));
    await flush();

    await confirmAction(root, '切换');
    await vi.waitFor(() => expect(toasts()).toContain('还有分块缺向量，暂时不能操作'));
    expect(onForce).not.toHaveBeenCalled();
    expect(onActed).toHaveBeenCalledTimes(1);
  });

  it('rolls back to the old space after confirming', async () => {
    const { root, onActed } = setup(migration('switched'));
    await flush();

    expect(await confirmAction(root, '回滚')).toBe('检索将改回「旧空间」的向量');
    expect(rollbackMigration).toHaveBeenCalledWith('kb1', 'm1');
    expect(onActed).toHaveBeenCalledTimes(1);
  });

  it('warns that retiring deletes the kept space for good', async () => {
    const { root } = setup(migration('switched'));
    await flush();

    expect(await confirmAction(root, '退役')).toBe('「旧空间」的向量会被删除，之后不能再回滚');
    expect(retireMigration).toHaveBeenCalledWith('kb1', 'm1');
  });

  it('names the new space when retiring after a rollback', async () => {
    const { root } = setup(migration('rolled_back'));
    await flush();

    expect(await confirmAction(root, '退役')).toBe(
      '「新空间」的向量会被删除，之后不能再切换到这个空间',
    );
  });

  it('cancels after warning that the vectors written so far are dropped', async () => {
    const { root, onActed } = setup(migration('failed'));
    await flush();

    expect(await confirmAction(root, '取消', '取消换模型')).toBe('已写入「新空间」的向量会被删除');
    expect(cancelMigration).toHaveBeenCalledWith('kb1', 'm1');
    expect(onActed).toHaveBeenCalledTimes(1);
  });

  it('retries a failed migration without asking', async () => {
    const { root, onActed } = setup(migration('failed'));
    await flush();

    findByText('重试', 'button', root)?.click();
    await vi.waitFor(() => expect(onActed).toHaveBeenCalledTimes(1));
    expect(retryMigration).toHaveBeenCalledWith('kb1', 'm1');
    expect(document.querySelector('.el-message-box')).toBeNull();
  });

  it('shows why a retry failed', async () => {
    vi.mocked(retryMigration).mockRejectedValue(problem(409, 'SPACE_MIGRATION_STATE'));
    const { root, onActed } = setup(migration('failed'));
    await flush();

    findByText('重试', 'button', root)?.click();
    await vi.waitFor(() => expect(toasts()).toContain('换模型任务当前的状态不允许这个操作'));
    expect(onActed).toHaveBeenCalledTimes(1);
  });
});
