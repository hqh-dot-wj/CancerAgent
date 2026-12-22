<script setup lang="ts">
import { ElTooltip } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import RunStatusTag from '@/views/agents/debug/RunStatusTag.vue';
import { useRunText } from '@/views/agents/debug/runText';
import type { CanvasNodeRun } from './runBridge';

/**
 * 外框右上角的运行状态（admin-agent-v1.md 第 5.3 节）：颜色加短词（agentRuns.status.*，沿用是 reused），
 * 结束了的写耗时；失败时悬停看错误码对应的文案。状态取画布当前显示的那次运行（runBridge 的 view）。
 * 容器里的节点（M2.4）另写轮次：「第 n / 总数 轮」，循环没有总数写「第 n 轮」（第 19 节）。
 */
defineOptions({ name: 'NodeRunBadge' });

const props = defineProps<{ run: CanvasNodeRun }>();

const { t } = useI18n();
const { duration, errorText } = useRunText();

const round = computed(() => {
  const current = props.run.round;
  if (!current) {
    return '';
  }
  const n = current.index + 1;
  return current.total === null
    ? t('agentContainers.run.round', { n })
    : t('agentContainers.run.roundOf', { n, total: current.total });
});

const elapsed = computed(() => (props.run.elapsedMs === null ? '' : duration(props.run.elapsedMs)));
const error = computed(() => {
  const code = props.run.errorCode;
  return code ? errorText({ code, message: code }) : '';
});
</script>

<template>
  <span class="node-run-badge" :data-status="run.status">
    <ElTooltip v-if="error" :content="error" placement="top">
      <span class="node-run-badge__tag"><RunStatusTag :status="run.status" /></span>
    </ElTooltip>
    <RunStatusTag v-else :status="run.status" />
    <span v-if="round" class="node-run-badge__round">{{ round }}</span>
    <span v-if="elapsed" class="node-run-badge__elapsed">{{ elapsed }}</span>
  </span>
</template>

<style scoped lang="scss">
.node-run-badge {
  display: inline-flex;
  flex: none;
  gap: 4px;
  align-items: center;

  &__tag {
    display: inline-flex;
  }

  &__round,
  &__elapsed {
    font-size: 11px;
    font-weight: 400;
    color: var(--ap-text-secondary);
  }
}
</style>
