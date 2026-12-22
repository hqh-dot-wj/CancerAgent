import type { NodeConfigOf } from '../../dsl/types';

/**
 * 知识检索节点的默认配置：同共用样例 default-configs.json，检索参数都不填（用知识库自己的设置），
 * 只有 rerank 默认开。新建节点用它；草稿里的节点缺了 config 时面板按它显示（同后端的默认值）。
 */
type KnowledgeRetrievalConfig = NodeConfigOf<'knowledge_retrieval'>;
type RetrievalOptions = NonNullable<KnowledgeRetrievalConfig['options']>;

function defaultOptions(): RetrievalOptions {
  return {
    top_n: null,
    candidates_per_route: null,
    rerank_candidates: null,
    rrf_k: null,
    vector_weight: null,
    keyword_weight: null,
    rerank_threshold: null,
    max_vector_distance: null,
    token_budget: null,
    neighbor_window: null,
    rerank_model_or_route: null,
    rerank: true,
    tags: null,
    include_expired: null,
    rewrite_query: null,
    query_model_or_route: null,
  };
}

export function defaultKnowledgeRetrievalConfig(): KnowledgeRetrievalConfig {
  return { query: '', kb_ids: [], options: defaultOptions() };
}
