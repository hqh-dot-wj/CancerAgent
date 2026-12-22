import { Search } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import { defaultKnowledgeRetrievalConfig } from './defaults';
import KnowledgeRetrievalCard from './KnowledgeRetrievalCard.vue';
import KnowledgeRetrievalPanel from './KnowledgeRetrievalPanel.vue';

/**
 * 知识检索节点（agent-v1.md 第 3.2 节）：按查询检索选的知识库（1–10 个），输出 result（array[object]），
 * 下游的智能体、大模型节点在「资料」里引用它。后端是 app/agent/dsl/nodes/knowledge_retrieval.py；
 * 默认配置见 defaults.ts。
 */
export const knowledgeRetrievalSpec = defineNodeSpec({
  type: 'knowledge_retrieval',
  milestone: 'M2.2',
  icon: Search,
  idPrefix: 'kb',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig: defaultKnowledgeRetrievalConfig,
  outlets: (config) => handlesOf('knowledge_retrieval', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('knowledge_retrieval', config, ctx.kind),
  card: KnowledgeRetrievalCard,
  panel: KnowledgeRetrievalPanel,
});

registerNode(knowledgeRetrievalSpec);
