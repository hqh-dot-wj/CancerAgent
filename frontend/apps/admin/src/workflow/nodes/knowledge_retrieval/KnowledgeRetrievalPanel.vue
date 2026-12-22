<script setup lang="ts">
import { ElForm } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import FieldCollapse from '../../controls/FieldCollapse.vue';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import KnowledgeBaseSelect from '../../controls/KnowledgeBaseSelect.vue';
import RetrievalOptionsFields from '../../controls/RetrievalOptionsFields.vue';
import TemplateField from '../../controls/TemplateField.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import { defaultKnowledgeRetrievalConfig } from './defaults';

/**
 * 知识检索节点的配置面板正文（admin-agent-v1.md 第 4.4 节）：查询（单行模板）、知识库（1–10 个）、
 * 检索参数（折叠，定位到里面的字段时自己展开）。修改一律 emit；disabled 时只读，不 emit。
 * 换了节点整个面板重建。
 */
defineOptions({ name: 'KnowledgeRetrievalPanel' });

const props = defineProps<NodePanelProps<'knowledge_retrieval'>>();

const emit = defineEmits<NodePanelEmits>();

const QUERY: ConfigPath = ['query'];
const OPTIONS_BASE: ConfigPath = ['options'];
const OPTIONS_COLLAPSE = 'retrievalOptions';

const { t } = useI18n();
/** 缺了 config 时按默认值显示（同后端） */
const config = computed(() => props.node.config ?? defaultKnowledgeRetrievalConfig());

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

function setKnowledgeBases(ids: string[]): void {
  apply(configOp(props.node.id, ['kb_ids'], ids));
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="knowledge-retrieval-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <TemplateField
      :graph="graph"
      :node-id="node.id"
      :path="QUERY"
      :label="t('agentNodes.fields.searchQuery')"
      :value="config.query"
      @apply="apply"
    />
    <IssueFormItem
      :node-id="node.id"
      path="/config/kb_ids"
      :label="t('agentNodes.fields.knowledgeBases')"
    >
      <KnowledgeBaseSelect
        :model-value="config.kb_ids ?? []"
        :placeholder="t('agentNodes.fields.knowledgeBases')"
        @update:model-value="setKnowledgeBases"
      />
    </IssueFormItem>
    <FieldCollapse :name="OPTIONS_COLLAPSE" :title="t('agentNodes.fields.retrievalOptions')">
      <RetrievalOptionsFields
        :node-id="node.id"
        :base="OPTIONS_BASE"
        :options="config.options"
        @apply="apply"
      />
    </FieldCollapse>
  </ElForm>
</template>
