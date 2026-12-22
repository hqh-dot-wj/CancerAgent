<script setup lang="ts">
import { computed } from 'vue';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { NodeCardProps } from '../spec';

/** 结束节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）：输出名。名字还空着的不列 */
defineOptions({ name: 'EndCard' });

const props = defineProps<NodeCardProps<'end'>>();

const names = computed(() =>
  (props.node.config?.outputs ?? []).map((output) => output.name).filter(Boolean),
);
</script>

<template>
  <SummaryTags :items="names" />
</template>
