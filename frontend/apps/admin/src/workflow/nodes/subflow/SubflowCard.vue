<script setup lang="ts">
import { computed } from 'vue';
import type { NodeCardProps } from '../spec';
import { agentBrief, useAgentIo } from './agentIo';

/** 子流程节点的画布卡片正文：目标智能体的名字，取不到时显示 ID；还没选时空着 */
defineOptions({ name: 'SubflowCard' });

const props = defineProps<NodeCardProps<'subflow'>>();

const agentId = computed(() => props.node.config?.agent_id ?? '');
const label = computed(() => agentBrief(agentId.value)?.name ?? agentId.value);

useAgentIo(() => [agentId.value]);
</script>

<template>
  <div v-if="label" class="subflow-card" :title="label">{{ label }}</div>
</template>

<style scoped lang="scss">
.subflow-card {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
