<script setup lang="ts">
import { computed } from 'vue';
import BindingList from '@/views/agents/bindings/BindingList.vue';
import { configOp } from '@/workflow/controls/fieldPath';
import type { GraphOp } from '@/workflow/dsl/graph';
import type { AgentConfig } from './simpleShape';

/**
 * 「工具」一组（M2.3，admin-agent-v1.md 第 3.3 节、第 4.4 节「工具绑定」）：智能体节点的 tool_binding_ids。
 * 列表、添加、编辑、删除绑定在 BindingList 里，这里只把勾选结果写回 nodeId 这个智能体节点（整个列表替换）。
 * 绑定和凭据要页面提供的上下文（provideAgentTools）：简单表单和画布上智能体节点的面板在没有时不放这一组。
 */
defineOptions({ name: 'ToolsSection' });

const props = defineProps<{
  nodeId: string;
  config: AgentConfig;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const selected = computed(() => props.config.tool_binding_ids ?? []);

function set(ids: string[]): void {
  emit('apply', configOp(props.nodeId, ['tool_binding_ids'], ids));
}
</script>

<template>
  <BindingList :node-id="nodeId" :selected="selected" @update:selected="set" />
</template>
