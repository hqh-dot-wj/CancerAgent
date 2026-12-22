<script setup lang="ts">
import { ElForm } from 'element-plus';
import type { GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import StartInputsField from './StartInputsField.vue';

/**
 * 开始节点的配置面板正文（admin-agent-v1.md 第 4.4 节）：输入字段。对话型固定有的用户问题（query）、
 * 文件（files）不在这里改。修改一律 emit；disabled 时只读，不 emit。
 * 换了节点（id 变了）整个面板重建，字段的问题按新的节点 id 对。
 */
defineOptions({ name: 'StartPanel' });

const props = defineProps<NodePanelProps<'start'>>();

const emit = defineEmits<NodePanelEmits>();

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="start-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <StartInputsField :node-id="node.id" :inputs="node.config?.inputs" @apply="apply" />
  </ElForm>
</template>
