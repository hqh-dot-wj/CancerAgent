import type { components } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api } from './client';
import { kbPath } from './knowledge';
import { toCursorPage } from './page';

type Schemas = components['schemas'];

/**
 * 换向量模型（蓝绿迁移）：从 from_space_id 回填到 to_space_id，校验通过后切换。
 * eval_report.metrics 里是新旧两个空间的评测指标；eval_passed 为假时切换要填理由。
 */
export type MigrationOut = Schemas['MigrationOut'];
export type MigrationStatus = Schemas['MigrationStatus'];
export type MigrationStartIn = Schemas['MigrationStartIn'];

/** 强制切换的理由长度（后端 MigrationSwitchIn.force_reason） */
export const FORCE_REASON_MIN_LENGTH = 5;
export const FORCE_REASON_MAX_LENGTH = 500;

/**
 * 已结束的状态，与后端 MIGRATION_FINISHED_STATUSES 一致。其余状态都占着知识库，不能再发起：
 * failed 可以重试或取消，switched、rolled_back 在保留期里可以回滚或退役。
 */
export const FINISHED_MIGRATION_STATUSES: readonly MigrationStatus[] = ['retired', 'canceled'];

/** 后台正在推进的状态：页面要轮询；ready、switched 等是在等人操作，不用轮询 */
export const RUNNING_MIGRATION_STATUSES: readonly MigrationStatus[] = [
  'preparing',
  'backfilling',
  'verifying',
];

/** 能退役的状态（保留期里）：退役会删掉旧空间的向量，之后不能回滚 */
export const RETIRABLE_MIGRATION_STATUSES: readonly MigrationStatus[] = ['switched', 'rolled_back'];

/** 能取消的状态：还没切换 */
export const CANCELABLE_MIGRATION_STATUSES: readonly MigrationStatus[] = [
  'preparing',
  'backfilling',
  'verifying',
  'ready',
  'failed',
];

function migrationPath(kbId: string, migrationId: string, suffix = ''): string {
  return kbPath(kbId, `/space-migrations/${encodeURIComponent(migrationId)}${suffix}`);
}

function migrationAction(kbId: string, migrationId: string, action: string): Promise<MigrationOut> {
  return api.request<MigrationOut>(migrationPath(kbId, migrationId, `/${action}`), {
    method: 'POST',
  });
}

/** 最近发起的在前 */
export async function listMigrations(
  kbId: string,
  cursor?: string,
  signal?: AbortSignal,
): Promise<CursorPage<MigrationOut>> {
  const page = await api.request<Schemas['CursorPage_MigrationOut_']>(
    kbPath(kbId, '/space-migrations'),
    { query: { cursor }, signal },
  );
  return toCursorPage(page);
}

export function getMigration(
  kbId: string,
  migrationId: string,
  signal?: AbortSignal,
): Promise<MigrationOut> {
  return api.request<MigrationOut>(migrationPath(kbId, migrationId), { signal });
}

/** 要 edit；已有未结束的迁移时返回 409 SPACE_MIGRATION_ACTIVE */
export function startMigration(kbId: string, body: MigrationStartIn): Promise<MigrationOut> {
  return api.request<MigrationOut>(kbPath(kbId, '/space-migrations'), { method: 'POST', body });
}

/**
 * 切到新空间。评测不达标时要 forceReason，没给时返回 409 EVAL_FORCE_REASON_REQUIRED；
 * 新空间还缺向量时返回 409 SPACE_MIGRATION_INCOMPLETE，迁移退回回填。
 */
export function switchMigration(
  kbId: string,
  migrationId: string,
  forceReason?: string,
): Promise<MigrationOut> {
  return api.request<MigrationOut>(migrationPath(kbId, migrationId, '/switch'), {
    method: 'POST',
    body: { force_reason: forceReason ?? null },
  });
}

/** 保留期里切回旧空间 */
export function rollbackMigration(kbId: string, migrationId: string): Promise<MigrationOut> {
  return migrationAction(kbId, migrationId, 'rollback');
}

/** 提前结束保留期：删掉不用的那个空间的向量 */
export function retireMigration(kbId: string, migrationId: string): Promise<MigrationOut> {
  return migrationAction(kbId, migrationId, 'retire');
}

export function cancelMigration(kbId: string, migrationId: string): Promise<MigrationOut> {
  return migrationAction(kbId, migrationId, 'cancel');
}

/** 失败的迁移从回填继续 */
export function retryMigration(kbId: string, migrationId: string): Promise<MigrationOut> {
  return migrationAction(kbId, migrationId, 'retry');
}
