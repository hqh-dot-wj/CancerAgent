import { can } from '@agent-platform/shared';
import { getKnowledgeBase, type KnowledgeBaseOut, listKnowledgeBases } from '@/api/knowledge';

/**
 * 智能体里能选的知识库（agent-v1.md 18.4：下拉只列自己能用的）。列表带 action=use，
 * 后端只返回自己是所有者或被授了「使用」及以上、没在删除的库。
 */

/** 一次搜多少个；下拉里不翻页，按名字搜 */
export const USABLE_KB_PAGE_SIZE = 50;

const USE = 'use';
const ACTIVE = 'active';

/** 已选的库现在还能不能用：取单个库时按 my_actions 和状态判断 */
export function kbUsable(kb: Pick<KnowledgeBaseOut, 'my_actions' | 'status'>): boolean {
  return can(kb.my_actions, USE) && kb.status === ACTIVE;
}

/** 按名字搜能用的库；q 为空时是最近更新的一页 */
export async function listUsableKnowledgeBases(
  q: string,
  signal?: AbortSignal,
): Promise<KnowledgeBaseOut[]> {
  const page = await listKnowledgeBases(
    { q: q.trim() || undefined, action: USE, limit: USABLE_KB_PAGE_SIZE },
    signal,
  );
  return page.items;
}

/**
 * 草稿里已选、搜索结果里没有的库，逐个取（最多 10 个，并行）：取到了看名字和能不能用，
 * 取不到的（删了、看不到）记为 null，界面上显示 ID 并标红。
 */
export async function describeKnowledgeBases(
  ids: readonly string[],
  signal?: AbortSignal,
): Promise<Map<string, KnowledgeBaseOut | null>> {
  const found = await Promise.all(ids.map((id) => getKnowledgeBase(id, signal).catch(() => null)));
  return new Map(ids.map((id, index) => [id, found[index] ?? null]));
}
