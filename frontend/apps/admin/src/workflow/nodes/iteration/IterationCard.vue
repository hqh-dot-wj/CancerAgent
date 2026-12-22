<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useCardGraph } from '../../controls/cardGraph';
import { useNodeNames } from '../../controls/labels';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { NodeCardProps } from '../spec';
import { PARALLELISM_DEFAULT } from './iteration';

/**
 * 迭代的卡片正文，在容器的标题栏下：「列表」引用的变量（节点名 / 输出名）；并行数大于 1 时跟一句「并行 n」。
 */
defineOptions({ name: 'IterationCard' });

const props = defineProps<NodeCardProps<'iteration'>>();

const { t } = useI18n();
const names = useNodeNames();
const graph = useCardGraph();

const items = computed(() => {
  const ref = props.node.config?.items?.ref;
  return ref ? [`${names.sourceName(graph.value, ref[0])} / ${ref[1]}`] : [];
});
const more = computed(() => {
  const parallelism = props.node.config?.parallelism ?? PARALLELISM_DEFAULT;
  return parallelism > PARALLELISM_DEFAULT
    ? t('agentContainers.card.parallel', { n: parallelism })
    : '';
});
</script>

<template>
  <SummaryTags :items="items" :more="more" />
</template>
