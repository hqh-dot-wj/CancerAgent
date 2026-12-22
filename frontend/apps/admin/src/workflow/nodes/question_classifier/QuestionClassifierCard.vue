<script setup lang="ts">
import { computed } from 'vue';
import OutletRow from '../../canvas/OutletRow.vue';
import { handlesOf } from '../../dsl/nodeIo';
import type { AgentKind, NodeOf } from '../../dsl/types';

/**
 * 问题分类的画布卡片正文（admin-agent-v1.md 第 4.4、15 节）：按出口的顺序一个类别一行，行里写类别名，
 * 每行是一个 OutletRow（出口和「+」在行的右侧）。没起名的类别只有出口，行里不写字。
 */
defineOptions({ name: 'QuestionClassifierCard' });

const props = defineProps<{
  node: NodeOf<'question_classifier'>;
  kind: AgentKind;
}>();

const rows = computed(() => {
  const config = props.node.config;
  const classes = config?.classes ?? [];
  const ids = config ? handlesOf('question_classifier', config) : [];
  return ids.map((id, index) => ({ id, name: classes[index]?.name ?? '' }));
});
</script>

<template>
  <div class="question-classifier-card">
    <OutletRow v-for="(row, index) in rows" :key="`${index}:${row.id}`" :outlet-id="row.id">
      <span v-if="row.name" class="question-classifier-card__name" :title="row.name">
        {{ row.name }}
      </span>
    </OutletRow>
  </div>
</template>

<style scoped lang="scss">
.question-classifier-card {
  display: flex;
  flex-direction: column;
  font-size: 12px;
  line-height: 20px;
  color: var(--ap-text-primary);

  &__name {
    display: block;
    min-width: 0;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}
</style>
