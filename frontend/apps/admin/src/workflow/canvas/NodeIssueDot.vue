<script setup lang="ts">
import { ElTooltip } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { Issue } from '../dsl/types';
import { useIssueMessage } from '../editor/issues';

/**
 * 外框上的问题标记（admin-agent-v1.md 第 4.4 节）：有 error 级的是红点，只有 warning 的是黄点；
 * 改过、还没保存（stale）时灰显。悬停列出问题文案。
 */
defineOptions({ name: 'NodeIssueDot' });

const props = defineProps<{ issues: readonly Issue[]; stale: boolean }>();

const { t } = useI18n();
const messageOf = useIssueMessage();

const level = computed(() =>
  props.issues.some((issue) => issue.level === 'error') ? 'error' : 'warning',
);
const lines = computed(() =>
  props.issues.map((issue, index) => ({ key: `${index}:${issue.code}`, text: messageOf(issue) })),
);
</script>

<template>
  <ElTooltip placement="top">
    <span
      class="node-issue-dot"
      :class="[`is-${level}`, { 'is-stale': stale }]"
      role="img"
      :aria-label="t(`agentEditor.issues.levels.${level}`)"
    />
    <template #content>
      <ul class="node-issue-dot__list">
        <li v-for="line in lines" :key="line.key">{{ line.text }}</li>
      </ul>
    </template>
  </ElTooltip>
</template>

<style scoped lang="scss">
.node-issue-dot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;

  &.is-error {
    background: var(--el-color-danger);
  }

  &.is-warning {
    background: var(--el-color-warning);
  }

  &.is-stale {
    background: var(--el-text-color-placeholder);
  }

  &__list {
    max-width: 280px;
    padding: 0;
    margin: 0;
    list-style: none;
  }
}
</style>
