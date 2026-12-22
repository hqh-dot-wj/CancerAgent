<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import FieldCollapse from '@/workflow/controls/FieldCollapse.vue';
import { configOp } from '@/workflow/controls/fieldPath';
import IssueFormItem from '@/workflow/controls/IssueFormItem.vue';
import LimitsFields from '@/workflow/controls/LimitsFields.vue';
import TemplateEditor from '@/workflow/controls/TemplateEditor.vue';
import type { GraphOp } from '@/workflow/dsl/graph';
import type { Graph } from '@/workflow/dsl/types';
import { ADVANCED_COLLAPSE, type AgentConfig } from './simpleShape';

/**
 * 「高级」：默认收起的折叠面板，定位到里面的字段时自己展开。showQuery 时有用户消息
 * （简单表单的对话型：默认就是用户的问题），有知识库时有检索查询（空时用用户消息），
 * 然后是智能体的上限。默认插槽排在最后：简单表单放整次运行的上限（画布上它在「流程设置」里）。
 * 改的是 nodeId 这个智能体节点。
 */
defineOptions({ name: 'AdvancedSection' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  config: AgentConfig;
  showQuery: boolean;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

defineSlots<{ default?: () => unknown }>();

const { t } = useI18n();
const knowledge = computed(() => props.config.knowledge ?? null);

function setQuery(value: string): void {
  emit('apply', configOp(props.nodeId, ['query'], value));
}

function setKnowledgeQuery(value: string): void {
  emit('apply', configOp(props.nodeId, ['knowledge', 'query'], value));
}
</script>

<template>
  <FieldCollapse :name="ADVANCED_COLLAPSE" :title="t('agentNodes.groups.advanced')">
    <IssueFormItem
      v-if="showQuery"
      :node-id="nodeId"
      path="/config/query"
      :label="t('agentNodes.fields.query')"
    >
      <TemplateEditor
        :model-value="config.query ?? ''"
        :graph="graph"
        :node-id="nodeId"
        multiline
        :aria-label="t('agentNodes.fields.query')"
        @update:model-value="setQuery"
      />
    </IssueFormItem>
    <IssueFormItem
      v-if="knowledge"
      :node-id="nodeId"
      path="/config/knowledge/query"
      :label="t('agentNodes.fields.knowledgeQuery')"
    >
      <TemplateEditor
        :model-value="knowledge.query ?? ''"
        :graph="graph"
        :node-id="nodeId"
        :placeholder="t('agentNodes.values.sameAsQuery')"
        :aria-label="t('agentNodes.fields.knowledgeQuery')"
        @update:model-value="setKnowledgeQuery"
      />
    </IssueFormItem>
    <LimitsFields :node-id="nodeId" :limits="config.limits" @apply="emit('apply', $event)" />
    <slot />
  </FieldCollapse>
</template>
