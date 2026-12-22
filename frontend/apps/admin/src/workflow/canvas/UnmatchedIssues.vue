<script setup lang="ts">
import { useIssueMessage, useUnmatchedIssues } from '../editor/issues';

/**
 * 配置区顶部：没有字段认领的问题（admin-agent-v1.md 第 4.6 节）——path 为空、面板里没有这个字段
 * （如 /config/cases/{i}/id 上的 HANDLE_RESERVED）。放在提供问题来源（provideIssueSource）的组件里面。
 */
defineOptions({ name: 'UnmatchedIssues' });

const unmatched = useUnmatchedIssues();
const messageOf = useIssueMessage();
</script>

<template>
  <ul v-if="unmatched.length > 0" class="unmatched-issues">
    <li
      v-for="(issue, index) in unmatched"
      :key="`${index}:${issue.code}`"
      class="unmatched-issues__item"
      :class="`is-${issue.level}`"
    >
      {{ messageOf(issue) }}
    </li>
  </ul>
</template>

<style scoped lang="scss">
.unmatched-issues {
  padding: 8px 12px;
  margin: 0 0 16px;
  list-style: none;
  background: var(--el-fill-color-light);
  border-radius: var(--el-border-radius-base);

  &__item {
    font-size: 13px;
    line-height: 22px;

    &.is-error {
      color: var(--el-color-danger);
    }

    &.is-warning {
      color: var(--el-color-warning);
    }
  }
}
</style>
