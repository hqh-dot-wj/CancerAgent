<script setup lang="ts">
import { computed } from 'vue';
import type { ReferenceOut } from '@/api/modelHub';
import StatusTag from '@/components/common/StatusTag.vue';
import { sortedReferences, useReferenceText } from './useReferenceText';

defineOptions({ name: 'ReferenceList' });

/** 引用：每处一行，类别短词 + 引用方名称 + 用在哪个字段；按类别、名称排 */
const props = defineProps<{
  items: readonly ReferenceOut[];
}>();

const { kindLabel, fieldLabel } = useReferenceText();
const rows = computed(() => sortedReferences(props.items));
</script>

<template>
  <ul class="reference-list">
    <li
      v-for="item in rows"
      :key="`${item.kind}:${item.id}:${item.field}`"
      class="reference-list__item"
    >
      <StatusTag tone="info" :label="kindLabel(item.kind)" />
      <span class="reference-list__label">{{ item.label || item.id }}</span>
      <span class="reference-list__field">{{ fieldLabel(item.field) }}</span>
    </li>
  </ul>
</template>

<style scoped lang="scss">
.reference-list {
  max-height: 240px;
  padding: 0;
  margin: 0;
  overflow-y: auto;
  list-style: none;

  &__item {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 6px 0;

    & + & {
      border-top: 1px solid var(--ap-border-color);
    }
  }

  &__label {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--ap-text-primary);
    white-space: nowrap;
  }

  &__field {
    margin-left: auto;
    font-size: 12px;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }
}
</style>
