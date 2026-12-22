<script setup lang="ts">
import { ElFormItem } from 'element-plus';
import { computed, type ComputedRef } from 'vue';
import { type FieldIssue, useFieldIssue } from '../editor/issues';
import { ISSUE_NODE_ATTR, ISSUE_PATH_ATTR } from './fieldFocus';

/**
 * 对得上问题的一个字段（admin-agent-v1.md 第 4.6 节）：按节点 id 和 JSON Pointer 取问题，显示在
 * ElFormItem 的 error；改过、还没保存的（stale）灰显，warning 用黄色。localError 是控件自己就地
 * 查出来的（如重名），优先显示。根元素上写着节点 id 和路径，focusField 按它们找字段。
 * - nodeId、path 挂载后不再变：路径变了（数组项）要换 key 重新挂载；
 * - nodeId 为 null 是整张图的字段（图上的 limits），根元素上的节点 id 写空串。
 */
defineOptions({ name: 'IssueFormItem' });

const props = withDefaults(
  defineProps<{
    nodeId: string | null;
    path: string;
    label?: string;
    localError?: string;
  }>(),
  { label: undefined, localError: '' },
);

defineSlots<{ default?: () => unknown }>();

const issue: ComputedRef<FieldIssue | null> = useFieldIssue(props.nodeId, props.path);

const message = computed(() => props.localError || issue.value?.message || '');

const tone = computed(() => {
  if (props.localError || !issue.value) {
    return undefined;
  }
  if (issue.value.stale) {
    return 'is-stale';
  }
  return issue.value.level === 'warning' ? 'is-warning' : undefined;
});

const attrs = computed(() => ({
  [ISSUE_NODE_ATTR]: props.nodeId ?? '',
  [ISSUE_PATH_ATTR]: props.path,
}));
</script>

<template>
  <ElFormItem :label="label" :error="message" :class="['issue-form-item', tone]" v-bind="attrs">
    <slot />
  </ElFormItem>
</template>

<style scoped lang="scss">
// Element Plus 的错误态（边框、文字）都取 --el-color-danger：换掉它就能改颜色
.issue-form-item {
  &.is-warning {
    --el-color-danger: var(--el-color-warning);
  }

  &.is-stale {
    --el-color-danger: var(--el-text-color-placeholder);
  }
}
</style>
