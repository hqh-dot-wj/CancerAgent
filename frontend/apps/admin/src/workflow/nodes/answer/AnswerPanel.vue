<script setup lang="ts">
import { ElForm } from 'element-plus';
import { useI18n } from 'vue-i18n';
import TemplateField from '../../controls/TemplateField.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';

/**
 * 回复节点的配置面板正文（admin-agent-v1.md 第 4.4 节）：回复内容（多行模板）。
 * 修改一律 emit；disabled 时只读，不 emit。换了节点整个面板重建。
 */
defineOptions({ name: 'AnswerPanel' });

const props = defineProps<NodePanelProps<'answer'>>();

const emit = defineEmits<NodePanelEmits>();

const TEXT_PATH: ConfigPath = ['text'];

const { t } = useI18n();

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="answer-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <TemplateField
      :graph="graph"
      :node-id="node.id"
      :path="TEXT_PATH"
      :label="t('agentNodes.fields.answerText')"
      :value="node.config?.text"
      multiline
      @apply="apply"
    />
  </ElForm>
</template>
