<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import IssueFormItem from '@/workflow/controls/IssueFormItem.vue';
import TemplateEditor from '@/workflow/controls/TemplateEditor.vue';
import type { GraphOp } from '@/workflow/dsl/graph';
import type { AgentKind, Graph } from '@/workflow/dsl/types';
import { AGENT_NODE_ID, type AgentConfig, agentOp } from './simpleShape';

/**
 * 「提示词」一组：系统提示词（只能引用 sys.*）；任务型的用户消息也在这里，对话型的放在「高级」里
 * （默认就是用户的问题，很少改）。
 */
defineOptions({ name: 'PromptSection' });

defineProps<{
  graph: Graph;
  kind: AgentKind;
  config: AgentConfig;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
</script>

<template>
  <IssueFormItem
    :node-id="AGENT_NODE_ID"
    path="/config/system_prompt"
    :label="t('agentNodes.fields.systemPrompt')"
  >
    <TemplateEditor
      :model-value="config.system_prompt ?? ''"
      :graph="graph"
      :node-id="AGENT_NODE_ID"
      trusted-only
      multiline
      :aria-label="t('agentNodes.fields.systemPrompt')"
      @update:model-value="emit('apply', agentOp(['system_prompt'], $event))"
    />
  </IssueFormItem>
  <IssueFormItem
    v-if="kind === 'task'"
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
</template>
