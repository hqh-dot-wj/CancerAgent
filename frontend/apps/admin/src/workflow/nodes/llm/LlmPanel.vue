<script setup lang="ts">
import { ElForm } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import ContextField from '../../controls/ContextField.vue';
import FieldGroup from '../../controls/FieldGroup.vue';
import HistoryTurnsField from '../../controls/HistoryTurnsField.vue';
import ModelField from '../../controls/ModelField.vue';
import TemplateField from '../../controls/TemplateField.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import { defaultLlmConfig } from './defaults';
import LlmOutputFields from './LlmOutputFields.vue';

/**
 * 大模型节点的配置面板正文（admin-agent-v1.md 第 4.4 节）：模型、备用模型；系统提示词（只能引用 sys.*）、
 * 用户消息、资料（引用上游知识检索的 result）、带上最近几轮（只有对话型）；输出格式、最大输出 token。
 * 修改一律 emit；disabled 时只读，不 emit。换了节点整个面板重建。
 */
defineOptions({ name: 'LlmPanel' });

const props = defineProps<NodePanelProps<'llm'>>();

const emit = defineEmits<NodePanelEmits>();

const SYSTEM_PROMPT: ConfigPath = ['system_prompt'];
const PROMPT: ConfigPath = ['prompt'];

const { t } = useI18n();
/** 缺了 config 时按默认值显示（同后端） */
const config = computed(() => props.node.config ?? defaultLlmConfig());
const chat = computed(() => props.graph.kind === 'chat');

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="llm-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <FieldGroup :title="t('agentNodes.groups.model')">
      <ModelField
        :node-id="node.id"
        :model="config.model"
        :fallbacks="config.fallback_models ?? []"
        @apply="apply"
      />
    </FieldGroup>
    <FieldGroup :title="t('agentNodes.groups.prompt')">
      <TemplateField
        :graph="graph"
        :node-id="node.id"
        :path="SYSTEM_PROMPT"
        :label="t('agentNodes.fields.systemPrompt')"
        :value="config.system_prompt"
        multiline
        trusted-only
        @apply="apply"
      />
      <TemplateField
        :graph="graph"
        :node-id="node.id"
        :path="PROMPT"
        :label="t('agentNodes.fields.query')"
        :value="config.prompt"
        multiline
        @apply="apply"
      />
      <ContextField :graph="graph" :node-id="node.id" :value="config.context" @apply="apply" />
      <HistoryTurnsField
        v-if="chat"
        :node-id="node.id"
        :value="config.history_turns"
        @apply="apply"
      />
    </FieldGroup>
    <FieldGroup :title="t('agentNodes.groups.output')">
      <LlmOutputFields :node-id="node.id" :config="config" @apply="apply" />
    </FieldGroup>
  </ElForm>
</template>
