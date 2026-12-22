<script setup lang="ts">
import { computed } from 'vue';
import { useAgentTools } from '@/views/agents/bindings/useAgentTools';
import type { NodeCardProps } from '../spec';
import { bindingLabel, operationLabel, operationOf } from './toolConfig';

/**
 * 工具节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）：「工具名 / 操作名」。名字从页面提供的绑定列表取
 * （useAgentTools，第一次用到时拉，各卡片共用）；没有列表、绑定已删或还没拉回来时只显示操作名。
 */
defineOptions({ name: 'ToolCard' });

const props = defineProps<NodeCardProps<'tool'>>();

const tools = useAgentTools();
tools?.bindings.ensure();

const summary = computed(() => {
  const config = props.node.config;
  const binding = tools?.bindings.byId(config?.binding_id);
  const operation = operationOf(binding, config?.operation);
  const operationText = operation ? operationLabel(operation) : (config?.operation ?? '');
  if (!binding || !tools) {
    return operationText;
  }
  const toolText = bindingLabel(binding, tools.bindings.items.value);
  return operationText ? `${toolText} / ${operationText}` : toolText;
});
</script>

<template>
  <p v-if="summary" class="tool-card" :title="summary">{{ summary }}</p>
</template>

<style scoped lang="scss">
.tool-card {
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  font-size: 12px;
  line-height: 20px;
  color: var(--el-text-color-regular);
  white-space: nowrap;
}
</style>
