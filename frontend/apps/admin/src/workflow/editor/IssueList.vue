<script setup lang="ts">
import { CircleCloseFilled, WarningFilled } from '@element-plus/icons-vue';
import { ElIcon } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';
import { findNode } from '../dsl/graph';
import type { Graph, Issue } from '../dsl/types';
import { useIssueMessage } from './issues';

/**
 * 问题列表（admin-agent-v1.md 第 4.6 节）：一行一个问题，级别图标、节点名（整张图的问题写「整个流程」）、
 * 文案；点一行触发 locate。工具栏的「问题」、发布弹窗、回滚被拒的弹窗都用它。计数由工具栏写，这里不写。
 *
 * 父组件照常写 @locate；没写时（回滚被拒的问题指向历史版本，定位不了）行不显示成能点的样子。
 * 要知道有没有监听，locate 写成 onLocate 这个 prop，不放进 defineEmits。
 */
defineOptions({ name: 'IssueList' });

const props = defineProps<{
  issues: readonly Issue[];
  /** 取节点名用；没有图时只显示节点 id */
  graph: Graph | null;
  /** 即 @locate：点了某一行 */
  onLocate?: (issue: Issue) => void;
}>();

const { t, te } = useI18n();
const messageOf = useIssueMessage();

/** 节点的 title；没写时用类型名；图里没有这个节点时用 id */
function nodeName(nodeId: string | null | undefined): string {
  if (!nodeId) {
    return t('agentEditor.issues.wholeGraph');
  }
  const node = findNode(props.graph, nodeId);
  if (!node) {
    return nodeId;
  }
  const typeKey = `agentNodes.types.${node.type}`;
  return node.title || (te(typeKey) ? t(typeKey) : node.id);
}

const locatable = computed(() => props.onLocate !== undefined);

function locate(issue: Issue): void {
  props.onLocate?.(issue);
}

const rows = computed(() =>
  props.issues.map((issue, index) => ({
    // 同一个问题码可能在同一处出现多次（如多个引用），按位置作键
    key: `${index}:${issue.code}`,
    issue,
    node: nodeName(issue.node_id),
    message: messageOf(issue),
  })),
);
</script>

<template>
  <ul v-if="rows.length" class="issue-list">
    <li v-for="row in rows" :key="row.key">
      <component
        :is="locatable ? 'button' : 'div'"
        :type="locatable ? 'button' : undefined"
        :class="['issue-list__row', { 'issue-list__row--locatable': locatable }]"
        :data-level="row.issue.level"
        @click="locate(row.issue)"
      >
        <ElIcon
          :class="['issue-list__icon', `issue-list__icon--${row.issue.level}`]"
          role="img"
          :aria-label="t(`agentEditor.issues.levels.${row.issue.level}`)"
        >
          <CircleCloseFilled v-if="row.issue.level === 'error'" />
          <WarningFilled v-else />
        </ElIcon>
        <span class="issue-list__node">{{ row.node }}</span>
        <span class="issue-list__message">{{ row.message }}</span>
      </component>
    </li>
  </ul>
  <EmptyState v-else :text="t('agentEditor.issues.empty')" />
</template>

<style scoped lang="scss">
.issue-list {
  padding: 0;
  margin: 0;
  list-style: none;

  &__row {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    width: 100%;
    padding: 8px 12px;
    font: inherit;
    line-height: 1.5;
    color: var(--ap-text-primary);
    text-align: left;
    background: none;
    border: 0;
    border-radius: 4px;

    &--locatable {
      cursor: pointer;

      &:hover,
      &:focus-visible {
        background: var(--el-fill-color-light);
      }
    }
  }

  &__icon {
    flex: none;
    margin-top: 3px;

    &--error {
      color: var(--el-color-danger);
    }

    &--warning {
      color: var(--el-color-warning);
    }
  }

  &__node {
    flex: none;
    max-width: 30%;
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }

  &__message {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
}
</style>
