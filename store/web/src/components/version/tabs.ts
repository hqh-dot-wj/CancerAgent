import type { VersionDetail } from '@/api/types';

/** 版本内容的页签，写在地址的 ?tab= 里 */
export const VERSION_TABS = ['overview', 'checks', 'files', 'diff', 'reviews'] as const;

export type VersionTab = (typeof VERSION_TABS)[number];

/** 没指定页签时先看哪个：没通过的直接看原因，是审核驳回的看审核意见，不然看检查报告 */
export function defaultTab(version: VersionDetail): VersionTab {
  if (version.status !== 'rejected') {
    return 'overview';
  }
  const rejected = version.reviews.some(
    (review) => review.version_id === version.id && review.decision === 'reject',
  );
  return rejected ? 'reviews' : 'checks';
}
