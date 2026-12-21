<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { HitOut } from '@/api/knowledgeRetrieval';
import EmptyState from '@/components/common/EmptyState.vue';
import HitCard from './HitCard.vue';

/**
 * 命中结果列表：命中测试页和用例弹窗的「找段落」共用。
 */
const props = withDefaults(
  defineProps<{
    hits: readonly HitOut[];
    selectable?: boolean;
    editable?: boolean;
    selected?: readonly string[];
    limit?: number;
  }>(),
  { selectable: false, editable: false, selected: () => [], limit: Number.POSITIVE_INFINITY },
);

const emit = defineEmits<{
  toggle: [hit: HitOut, checked: boolean];
  bindQuestion: [hit: HitOut];
  editParagraph: [hit: HitOut];
}>();

const { t } = useI18n();
const chosen = computed(() => new Set(props.selected));
const full = computed(() => props.selected.length >= props.limit);
</script>

<template>
  <EmptyState v-if="hits.length === 0" :text="t('kbRetrieval.hit.noHits')" />
  <ol v-else class="hit-results">
    <li v-for="hit in hits" :key="hit.paragraph_id">
      <HitCard
        :hit="hit"
        :selectable="selectable"
        :editable="editable"
        :checked="chosen.has(hit.paragraph_id)"
        :disabled="full"
        @update:checked="emit('toggle', hit, $event)"
        @bind-question="emit('bindQuestion', $event)"
        @edit-paragraph="emit('editParagraph', $event)"
      />
    </li>
  </ol>
</template>

<style scoped lang="scss">
.hit-results {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0;
  margin: 0;
  list-style: none;
}
</style>
