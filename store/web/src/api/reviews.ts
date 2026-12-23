import { apiPath, request } from './http';
import type { ChecklistItem, CursorPage, ReviewQueueItem, VersionBrief } from './types';

/** 审核队列与审核（docs/design/store-v1.md 4.7） */

export function listReviews(cursor?: string): Promise<CursorPage<ReviewQueueItem>> {
  return request('/reviews', { query: { cursor } });
}

/** 认领；自己已经认领的重新计时 */
export function claimReview(versionId: string): Promise<ReviewQueueItem> {
  return request(apiPath`/reviews/${versionId}/claim`, { method: 'POST' });
}

export function approveVersion(
  versionId: string,
  input: { checklist: ChecklistItem[]; comment?: string },
): Promise<VersionBrief> {
  return request(apiPath`/reviews/${versionId}/approve`, { method: 'POST', body: input });
}

export function rejectVersion(versionId: string, comment: string): Promise<VersionBrief> {
  return request(apiPath`/reviews/${versionId}/reject`, { method: 'POST', body: { comment } });
}

export function recheckVersion(versionId: string): Promise<VersionBrief> {
  return request(apiPath`/reviews/${versionId}/recheck`, { method: 'POST' });
}
