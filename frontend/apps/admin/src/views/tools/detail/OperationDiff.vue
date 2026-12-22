<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { DiffKind, DiffLine } from './operationDiff';

/** 逐行对比：删掉的行淡红底「-」，新增的行淡绿底「+」，折叠的没变的行写行数 */
defineOptions({ name: 'OperationDiff' });

defineProps<{
  lines: readonly DiffLine[];
}>();

const MARKS: Readonly<Record<DiffKind, string>> = {
  same: ' ',
  added: '+',
  removed: '-',
  skipped: '',
};

const { t } = useI18n();
</script>

<template>
  <div class="operation-diff">
    <div
      v-for="(line, index) in lines"
      :key="index"
      :class="['operation-diff__line', `operation-diff__line--${line.kind}`]"
    >
      <span class="operation-diff__mark">{{ MARKS[line.kind] }}</span>
      <span v-if="line.kind === 'skipped'" class="operation-diff__text">
        {{ t('tools.operations.skippedLines', { n: line.count ?? 0 }) }}
      </span>
      <span v-else class="operation-diff__text">{{ line.text }}</span>
    </div>
  </div>
</template>

<style scoped lang="scss">
.operation-diff {
  overflow: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.6;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;

  &__line {
    display: flex;
    min-width: max-content;
    padding: 0 8px;

    &--added {
      background: var(--el-color-success-light-9);
    }

    &--removed {
      background: var(--el-color-danger-light-9);
    }

    &--skipped {
      color: var(--ap-text-secondary);
      background: var(--el-fill-color-lighter);
    }
  }

  &__mark {
    flex: none;
    width: 16px;
    color: var(--ap-text-secondary);
    user-select: none;
  }

  &__text {
    white-space: pre;
  }
}
</style>
