<script setup lang="ts">
import { computed } from 'vue';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { AgentKind, NodeOf } from '../../dsl/types';

/**
 * 变量赋值的画布卡片正文（admin-agent-v1.md 第 4.4 节）：被写的会话变量名；同一个变量写了几次只列一次，
 * 没选变量的行不列。出口只有 out，由外框画。
 */
defineOptions({ name: 'VariableAssignerCard' });

const props = defineProps<{
  node: NodeOf<'variable_assigner'>;
  kind: AgentKind;
}>();

const names = computed(() => {
  const written = (props.node.config?.items ?? []).map((item) => item.variable ?? '');
  return [...new Set(written.filter(Boolean))];
});
</script>

<template>
  <SummaryTags :items="names" />
</template>
