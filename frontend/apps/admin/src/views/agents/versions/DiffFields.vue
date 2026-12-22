<script setup lang="ts">
import { Right } from '@element-plus/icons-vue';
import { ElIcon } from 'element-plus';
import { computed } from 'vue';
import { changeTexts } from './diffText';
import DiffValue from './DiffValue.vue';
import type { FieldChange } from './graphDiff';

/** 版本对比里的字段行：JSON 路径，旧值 → 新值 */
defineOptions({ name: 'DiffFields' });

const props = defineProps<{ fields: readonly FieldChange[] }>();

const rows = computed(() =>
  props.fields.map((field) => {
    const [before, after] = changeTexts(field.before, field.after);
    return { path: field.path, before, after };
  }),
);
</script>

<template>
  <ul class="diff-fields">
    <li v-for="row in rows" :key="row.path" class="diff-fields__row">
      <code class="diff-fields__path">{{ row.path }}</code>
      <DiffValue :text="row.before" side="before" />
      <ElIcon class="diff-fields__arrow" aria-hidden="true"><Right /></ElIcon>
      <DiffValue :text="row.after" side="after" />
    </li>
  </ul>
</template>

<style scoped lang="scss">
.diff-fields {
  display: grid;
  gap: 6px;
  padding: 0;
  margin: 0;
  list-style: none;

  &__row {
    display: grid;
    grid-template-columns: minmax(120px, 1fr) minmax(0, 2fr) auto minmax(0, 2fr);
    gap: 8px;
    align-items: start;
  }

  &__path {
    padding-top: 4px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    line-height: 1.6;
    color: var(--ap-text-secondary);
    overflow-wrap: anywhere;
  }

  &__arrow {
    margin-top: 7px;
    color: var(--ap-text-secondary);
  }
}
</style>
