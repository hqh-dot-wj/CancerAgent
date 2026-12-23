<script setup lang="ts">
import { computed } from 'vue';
import type { DiffLine } from '@/api/types';
import { revealInvisible } from '@/utils/invisible';
import { diffRows } from './lines';

/** 一个文件的逐行差异，纯文本；省略了没变的行的地方有一条分隔（docs/design/store-v1.md 4.7） */
const props = defineProps<{
  lines: readonly DiffLine[];
}>();

const SIGNS: Readonly<Record<DiffLine['kind'], string>> = {
  context: ' ',
  added: '+',
  removed: '-',
};

const rows = computed(() => diffRows(props.lines));
</script>

<template>
  <div class="diff-view" tabindex="0">
    <div class="diff-view__body">
      <template v-for="({ line, gap }, index) in rows" :key="index">
        <div v-if="gap" class="diff-view__gap" aria-hidden="true">⋯</div>
        <div class="diff-view__line" :class="`diff-view__line--${line.kind}`">
          <span class="diff-view__number">{{ line.old_line }}</span>
          <span class="diff-view__number">{{ line.new_line }}</span>
          <span class="diff-view__sign">{{ SIGNS[line.kind] }}</span>
          <span class="diff-view__text">{{ revealInvisible(line.text) }}</span>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped lang="scss">
.diff-view {
  overflow: auto;
  font-family: var(--ap-font-mono);
  font-size: 12.5px;
  line-height: 20px;
  color: var(--ap-text-primary);

  &:focus-visible {
    outline: 2px solid var(--el-color-primary);
    outline-offset: -2px;
  }

  &__body {
    width: max-content;
    min-width: 100%;
    padding: 8px 0;
  }

  &__line {
    display: flex;
    white-space: pre;

    &--added {
      background: var(--ap-diff-added);
    }

    &--removed {
      background: var(--ap-diff-removed);
    }
  }

  &__number {
    flex: none;
    width: 48px;
    padding-right: 8px;
    color: var(--ap-text-secondary);
    text-align: right;
    user-select: none;
  }

  &__sign {
    flex: none;
    width: 20px;
    text-align: center;
    user-select: none;
  }

  &__text {
    padding-right: 16px;
    tab-size: 4;
  }

  &__gap {
    padding-left: 40px;
    color: var(--ap-text-secondary);
    user-select: none;
    background: var(--ap-bg-muted);
  }
}
</style>
