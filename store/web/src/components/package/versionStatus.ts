import type { RiskLevel, VersionBrief, VersionStatus } from '@/api/types';
import type { StatusTone } from '@/components/common/types';

/** 版本的状态怎么显示、能做什么（docs/design/store-v1.md 4.2 的权限表、4.5、4.8） */

export const VERSION_STATUSES: readonly VersionStatus[] = [
  'checking',
  'rejected',
  'in_review',
  'signing',
  'published',
  'withdrawn',
  'revoked',
];

export const STATUS_TONES: Readonly<Record<VersionStatus, StatusTone>> = {
  checking: 'primary',
  rejected: 'danger',
  in_review: 'warning',
  signing: 'primary',
  published: 'success',
  withdrawn: 'info',
  revoked: 'danger',
};

export const RISK_TONES: Readonly<Record<RiskLevel, StatusTone>> = {
  L0: 'success',
  L1: 'primary',
  L2: 'warning',
  L3: 'danger',
};

type StatusOf = Pick<VersionBrief, 'status' | 'pending_status'>;

/** 状态会自己变：在检查、在签名，或者撤回、恢复、吊销等着生效。页面据此轮询 */
export function isSettling(version: StatusOf): boolean {
  const { status, pending_status: pending } = version;
  return status === 'checking' || status === 'signing' || pending !== null;
}

export interface Actor {
  isStaff: boolean;
  /** 发布者没有停用 */
  canPublish: boolean;
}

export interface VersionActions {
  withdraw: boolean;
  restore: boolean;
  revoke: boolean;
  recheck: boolean;
}

const REVOCABLE: ReadonlySet<VersionStatus> = new Set(['signing', 'published', 'withdrawn']);
const RECHECKABLE: ReadonlySet<VersionStatus> = new Set(['rejected', 'in_review']);

/** 现在能对这个版本做什么。已经有等着生效的变动时，只有吊销还能提交 */
export function versionActions(version: StatusOf, actor: Actor): VersionActions {
  const { status, pending_status: pending } = version;
  const operable = (actor.isStaff || actor.canPublish) && pending === null;
  return {
    withdraw: operable && status === 'published',
    restore: operable && status === 'withdrawn',
    revoke: actor.isStaff && REVOCABLE.has(status) && pending !== 'revoked',
    recheck: actor.isStaff && RECHECKABLE.has(status) && pending === null,
  };
}
