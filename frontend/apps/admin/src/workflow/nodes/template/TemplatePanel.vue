<script setup lang="ts">
import { ElForm } from 'element-plus';
import { useI18n } from 'vue-i18n';
import TemplateField from '../../controls/TemplateField.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';

/**
 * 模板节点的配置面板正文（admin-agent-v1.md 第 4.4 节）：模板（多行，可插变量），渲染结果是 output。
 * 修改一律 emit；disabled 时只读，不 emit。换了节点整个面板重建。
 */
defineOptions({ name: 'TemplatePanel' });

const props = defineProps<NodePanelProps<'template'>>();

const emit = defineEmits<NodePanelEmits>();

const TEMPLATE_PATH: ConfigPath = ['template'];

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
    class="template-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <TemplateField
      :graph="graph"
      :node-id="node.id"
      :path="TEMPLATE_PATH"
      :label="t('agentNodes.fields.template')"
      :value="node.config?.template"
      multiline
      @apply="apply"
    />
  </ElForm>
</template>
