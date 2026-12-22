<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import { configOp } from '@/workflow/controls/fieldPath';
import IssueFormItem from '@/workflow/controls/IssueFormItem.vue';
import TemplateEditor from '@/workflow/controls/TemplateEditor.vue';
import type { GraphOp } from '@/workflow/dsl/graph';
import type { Graph } from '@/workflow/dsl/types';
import type { AgentConfig } from './simpleShape';

/**
 * 「提示词」一组：系统提示词（只能引用 sys.*），showQuery 时还有用户消息。改的是 nodeId 这个智能体节点。
 * 简单表单里只有任务型在这里放用户消息（对话型的默认就是用户的问题，很少改，放在「高级」里）；
 * 画布的智能体面板两种类型都放在这里（新建的节点用户消息是空的）。
 */
defineOptions({ name: 'PromptSection' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  config: AgentConfig;
  showQuery: boolean;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();

function apply(key: 'system_prompt' | 'query', value: string): void {
  emit('apply', configOp(props.nodeId, [key], value));
}
</script>

<template>
  <IssueFormItem
    :node-id="nodeId"
    path="/config/system_prompt"
    :label="t('agentNodes.fields.systemPrompt')"
  >
    <TemplateEditor
      :model-value="config.system_prompt ?? ''"
      :graph="graph"
      :node-id="nodeId"
      trusted-only
      multiline
      :aria-label="t('agentNodes.fields.systemPrompt')"
      @update:model-value="apply('system_prompt', $event)"
    />
  </IssueFormItem>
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
      @update:model-value="apply('query', $event)"
    />
  </IssueFormItem>
</template>
