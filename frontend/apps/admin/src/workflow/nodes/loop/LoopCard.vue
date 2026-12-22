<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { NodeCardProps } from '../spec';
import { LOOP_ITERATIONS_DEFAULT, variablesOf } from './loop';

/** 循环的卡片正文，在容器的标题栏下：循环变量名（名字还空着的不列），后面跟「最多 n 轮」 */
defineOptions({ name: 'LoopCard' });

const props = defineProps<NodeCardProps<'loop'>>();

const { t } = useI18n();

const names = computed(() =>
  variablesOf(props.node)
    .map((item) => item.name)
    .filter(Boolean),
);
const more = computed(() =>
  t('agentContainers.card.maxRounds', {
    n: props.node.config?.max_iterations ?? LOOP_ITERATIONS_DEFAULT,
  }),
);
</script>

<template>
  <SummaryTags v-if="names.length > 0" :items="names" :more="more" />
  <span v-else class="loop-card__rounds">{{ more }}</span>
</template>

<style scoped lang="scss">
.loop-card__rounds {
  font-size: 12px;
  line-height: 20px;
  color: var(--ap-text-secondary);
}
</style>
