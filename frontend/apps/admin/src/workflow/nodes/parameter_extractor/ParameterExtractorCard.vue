<script setup lang="ts">
import { computed } from 'vue';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { AgentKind, NodeOf } from '../../dsl/types';

/**
 * 参数提取的画布卡片正文（admin-agent-v1.md 第 4.4 节）：参数名；名字还空着的不列。出口只有 out，由外框画。
 */
defineOptions({ name: 'ParameterExtractorCard' });

const props = defineProps<{
  node: NodeOf<'parameter_extractor'>;
  kind: AgentKind;
}>();

const names = computed(() =>
  (props.node.config?.parameters ?? []).map((item) => item.name).filter(Boolean),
);
</script>

<template>
  <SummaryTags :items="names" />
</template>
