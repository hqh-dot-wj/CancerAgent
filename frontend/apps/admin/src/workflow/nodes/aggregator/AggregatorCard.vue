<script setup lang="ts">
import { computed } from 'vue';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { NodeCardProps } from '../spec';
import { groupsOf } from './groups';

/** 聚合节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）：组名。名字还空着的不列 */
defineOptions({ name: 'AggregatorCard' });

const props = defineProps<NodeCardProps<'aggregator'>>();

const names = computed(() =>
  groupsOf(props.node)
    .map((group) => group.name)
    .filter(Boolean),
);
</script>

<template>
  <SummaryTags :items="names" />
</template>
