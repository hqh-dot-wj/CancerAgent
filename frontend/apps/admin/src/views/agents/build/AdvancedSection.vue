<script setup lang="ts">
import { ElCollapse, ElCollapseItem } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { LimitBounds } from '@/api/agents';
import IssueFormItem from '@/workflow/controls/IssueFormItem.vue';
import LimitsFields from '@/workflow/controls/LimitsFields.vue';
import RunLimitsFields from '@/workflow/controls/RunLimitsFields.vue';
import TemplateEditor from '@/workflow/controls/TemplateEditor.vue';
import type { GraphOp } from '@/workflow/dsl/graph';
import type { AgentKind, Graph } from '@/workflow/dsl/types';
import { ADVANCED_COLLAPSE, AGENT_NODE_ID, type AgentConfig, agentOp } from './simpleShape';

/**
 * 「高级」：默认收起的折叠面板。对话型的用户消息（默认就是用户的问题）、检索查询（有知识库时，
 * 空时用用户消息）、智能体的上限，以及整次运行的上限（另起「整次运行」一行，和智能体的上限分开）。
 */
defineOptions({ name: 'AdvancedSection' });

const props = defineProps<{
  graph: Graph;
  kind: AgentKind;
  config: AgentConfig;
  limitBounds: LimitBounds | null;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const open = defineModel<boolean>('open', { default: false });

const { t } = useI18n();
const knowledge = computed(() => props.config.knowledge ?? null);

const openNames = computed({
  get: () => (open.value ? [ADVANCED_COLLAPSE] : []),
  set: (names: string[]) => {
    open.value = names.includes(ADVANCED_COLLAPSE);
  },
});
</script>

<template>
  <ElCollapse v-model="openNames" class="advanced-section">
    <ElCollapseItem
      :name="ADVANCED_COLLAPSE"
      :title="t('agentNodes.groups.advanced')"
      :data-collapse="ADVANCED_COLLAPSE"
    >
      <IssueFormItem
        v-if="kind === 'chat'"
        :node-id="AGENT_NODE_ID"
        path="/config/query"
        :label="t('agentNodes.fields.query')"
      >
        <TemplateEditor
          :model-value="config.query ?? ''"
          :graph="graph"
          :node-id="AGENT_NODE_ID"
          multiline
          :aria-label="t('agentNodes.fields.query')"
          @update:model-value="emit('apply', agentOp(['query'], $event))"
        />
      </IssueFormItem>
      <IssueFormItem
        v-if="knowledge"
        :node-id="AGENT_NODE_ID"
        path="/config/knowledge/query"
        :label="t('agentNodes.fields.knowledgeQuery')"
      >
        <TemplateEditor
          :model-value="knowledge.query ?? ''"
          :graph="graph"
          :node-id="AGENT_NODE_ID"
          :placeholder="t('agentNodes.values.sameAsQuery')"
          :aria-label="t('agentNodes.fields.knowledgeQuery')"
          @update:model-value="emit('apply', agentOp(['knowledge', 'query'], $event))"
        />
      </IssueFormItem>
      <LimitsFields
        :node-id="AGENT_NODE_ID"
        :limits="config.limits"
        @apply="emit('apply', $event)"
      />
      <h4 class="advanced-section__title">{{ t('agentNodes.groups.runLimits') }}</h4>
      <RunLimitsFields
        :limits="graph.limits"
        :bounds="limitBounds"
        @apply="emit('apply', $event)"
      />
    </ElCollapseItem>
  </ElCollapse>
</template>

<style scoped lang="scss">
.advanced-section {
  &__title {
    margin: 0 0 8px;
    font-size: 13px;
    font-weight: 500;
    color: var(--ap-text-secondary);
  }
}
</style>
