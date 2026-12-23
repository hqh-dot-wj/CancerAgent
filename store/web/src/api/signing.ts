import { request } from './http';
import type { SigningStatus } from './types';

/** 签名状态（docs/design/store-v1.md 4.9、第 5 节） */

export function getSigning(): Promise<SigningStatus> {
  return request('/admin/signing');
}

/** 只是投递任务，签名由 store-worker 做 */
export function resignMetadata(): Promise<SigningStatus> {
  return request('/admin/signing/resign', { method: 'POST' });
}
