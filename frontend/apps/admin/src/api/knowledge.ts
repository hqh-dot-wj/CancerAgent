import type { components, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api } from './client';
import { toCursorPage } from './page';

type Schemas = components['schemas'];

/**
 * 知识库：my_actions 是当前登录人在这个库上能做的动作（view、use、edit、grant、transfer、delete）；
 * pending_space_id 是换模型的目标空间，previous_space_id 是保留期里的旧空间。
 */
export type KnowledgeBaseOut = Schemas['KnowledgeBaseOut'];
export type KnowledgeBaseStatus = Schemas['KnowledgeBaseStatus'];
export type KnowledgeBaseCreateIn = Schemas['KnowledgeBaseCreateIn'];
/** 只改传了的字段 */
export type KnowledgeBaseUpdateIn = Schemas['KnowledgeBaseUpdateIn'];
export type ChunkPolicy = Schemas['ChunkPolicy'];
export type RetrievalDefaults = Schemas['RetrievalDefaults'];
export type ParseMode = Schemas['ParseMode'];
export type ReindexQueuedOut = Schemas['ReindexQueuedOut'];
export type TermOut = Schemas['TermOut'];
/** knowledge_base.last_eval 的摘要；没评测过时 KnowledgeBaseOut.last_eval 为空 */
export type KbLastEvalOut = Schemas['KbLastEvalOut'];
/** 平台配没配知识库的默认 OCR、重排、图片理解模型：知识库上不选时用它，没配就不用 */
export type KbModelDefaultsOut = Schemas['KbModelDefaultsOut'];
/** 本库最近 days 天的模型调用合计，by_purpose 按用途（UsagePurpose 的值，空为未标注）拆开 */
export type KbUsageOut = Schemas['KbUsageOut'];
export type KbUsagePurposeOut = Schemas['KbUsagePurposeOut'];
export type KbUsageQuery = NonNullable<
  operations['kb_usage_endpoint_api_admin_v1_knowledge_bases__kb_id__usage_get']['parameters']['query']
>;
/** 未删除文档的标签和文档数，按数量倒序 */
export type TagCountOut = Schemas['TagCountOut'];
/** 术语列表的筛选：q 按主词或任一同义词匹配（不分全半角、大小写） */
export type TermListFilter = { q?: string };

/** 列表查询：q 模糊匹配名称 */
export type KnowledgeBaseListQuery = NonNullable<
  operations['list_knowledge_bases_endpoint_api_admin_v1_knowledge_bases_get']['parameters']['query']
>;

export const KNOWLEDGE_PATH = '/admin/v1/knowledge-bases';

/** 知识库下的路径：kbPath(id, '/documents') → /admin/v1/knowledge-bases/{id}/documents */
export function kbPath(kbId: string, suffix = ''): string {
  return `${KNOWLEDGE_PATH}/${encodeURIComponent(kbId)}${suffix}`;
}

/** 当前登录人能看到的知识库（按授权过滤，管理员按 read_any / manage_any），按更新时间倒序 */
export async function listKnowledgeBases(
  query: KnowledgeBaseListQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<KnowledgeBaseOut>> {
  const page = await api.request<Schemas['CursorPage_KnowledgeBaseOut_']>(KNOWLEDGE_PATH, {
    query,
    signal,
  });
  return toCursorPage(page);
}

/** 有任一动作就给（只有 knowledge.manage_any 也可以，my_actions 里没有 view）；一个也没有时 404 */
export function getKnowledgeBase(kbId: string, signal?: AbortSignal): Promise<KnowledgeBaseOut> {
  return api.request<KnowledgeBaseOut>(kbPath(kbId), { signal });
}

/** 只要求登录 */
export function getModelDefaults(signal?: AbortSignal): Promise<KbModelDefaultsOut> {
  return api.request<KbModelDefaultsOut>(`${KNOWLEDGE_PATH}/model-defaults`, { signal });
}

/** 要 knowledge.create；创建人成为所有者 */
export function createKnowledgeBase(body: KnowledgeBaseCreateIn): Promise<KnowledgeBaseOut> {
  return api.request<KnowledgeBaseOut>(KNOWLEDGE_PATH, { method: 'POST', body });
}

/** 要 edit；改分块策略不会自动重建，要再调 reindexKnowledgeBase */
export function updateKnowledgeBase(
  kbId: string,
  body: KnowledgeBaseUpdateIn,
): Promise<KnowledgeBaseOut> {
  return api.request<KnowledgeBaseOut>(kbPath(kbId), { method: 'PATCH', body });
}

/** 要 delete；后台异步清理，返回 202 后知识库进入 deleting */
export async function deleteKnowledgeBase(kbId: string): Promise<void> {
  await api.request<unknown>(kbPath(kbId), { method: 'DELETE' });
}

/** 要 edit；reparse 为真时从原文件重新解析，否则只重新分块和向量化 */
export function reindexKnowledgeBase(kbId: string, reparse = false): Promise<ReindexQueuedOut> {
  return api.request<ReindexQueuedOut>(kbPath(kbId, '/reindex'), {
    method: 'POST',
    body: { reparse },
  });
}

// ---------------------------------------------------------------- 术语（jieba 自定义词）

export async function listTerms(
  kbId: string,
  cursor?: string,
  filter: TermListFilter = {},
  signal?: AbortSignal,
): Promise<CursorPage<TermOut>> {
  const page = await api.request<Schemas['CursorPage_TermOut_']>(kbPath(kbId, '/terms'), {
    query: { cursor, q: filter.q || undefined },
    signal,
  });
  return toCursorPage(page);
}

/** 要 edit；一次最多 200 个，已有的跳过，返回实际新增的 */
export function addTerms(kbId: string, terms: string[]): Promise<TermOut[]> {
  return api.request<TermOut[]>(kbPath(kbId, '/terms'), { method: 'POST', body: { terms } });
}

/** 要 edit；更新单条术语的同义词列表 */
export function updateTermSynonyms(
  kbId: string,
  termId: string,
  synonyms: string[],
): Promise<TermOut> {
  return api.request<TermOut>(kbPath(kbId, `/terms/${encodeURIComponent(termId)}`), {
    method: 'PATCH',
    body: { synonyms },
  });
}

export async function removeTerm(kbId: string, termId: string): Promise<void> {
  await api.request<unknown>(kbPath(kbId, `/terms/${encodeURIComponent(termId)}`), {
    method: 'DELETE',
  });
}

// ---------------------------------------------------------------- 读数

/** 要 view：本库（document_id 给了时只算这份文档）最近 days 天（默认 30）的模型花费 */
export function getKbUsage(
  kbId: string,
  query: KbUsageQuery = {},
  signal?: AbortSignal,
): Promise<KbUsageOut> {
  return api.request<KbUsageOut>(kbPath(kbId, '/usage'), { query, signal });
}

/** 要 view：文档筛选、命中测试标签过滤的选项 */
export function listDocumentTags(kbId: string, signal?: AbortSignal): Promise<TagCountOut[]> {
  return api.request<TagCountOut[]>(kbPath(kbId, '/document-tags'), { signal });
}
