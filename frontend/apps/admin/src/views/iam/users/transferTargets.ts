import type { DirectorySearchQuery, SubjectOut } from '@/api/directory';
import { listUsers } from '@/api/users';
import { userBriefSubject } from '@/components/iam/subject';

/** 每次最多列出的用户数，与选人接口的默认条数一致（DIRECTORY_LIMIT_DEFAULT） */
export const TRANSFER_TARGET_LIMIT = 20;

/**
 * 删除用户时「转移给」的候选：启用中的用户，换成选人框用的主体格式。
 * 用户页本身要 iam.user.read，走用户列表接口，转移就不再依赖 iam.directory.read。
 */
export async function searchTransferTargets(
  query: DirectorySearchQuery,
  signal: AbortSignal,
): Promise<SubjectOut[]> {
  const page = await listUsers(
    { q: query.q, status: 'active', limit: TRANSFER_TARGET_LIMIT },
    signal,
  );
  return page.items.map(userBriefSubject);
}
