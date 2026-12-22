<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import type { Countdown } from './useCountdown';

/**
 * 确认卡片、人工输入表单共用的外框（admin-agent-v1.md 第 5.7 节）：标题行右边是剩余时间，悬停看截止时间；
 * 到点后换成「已超时」，409 以后换成「已处理」并去掉按钮。不写操作说明。
 */
defineProps<{
  deadline: string;
  countdown: Countdown;
  /** 409：已超时或在别处处理过 */
  closed: boolean;
}>();

defineSlots<{
  title(): unknown;
  default(): unknown;
  actions(): unknown;
}>();

const { t } = useI18n();
</script>

<template>
  <section class="pending-card" :class="{ 'is-settled': closed || countdown.expired }">
    <header class="pending-card__head">
      <div class="pending-card__title"><slot name="title" /></div>
      <StatusTag v-if="closed" tone="info" :label="t('agentRuns.pending.handled')" />
      <StatusTag
        v-else-if="countdown.expired"
        tone="warning"
        :label="t('agentRuns.pending.expired')"
      />
      <span v-else class="pending-card__countdown" :title="formatDateTime(deadline)">
        {{ t('agentRuns.pending.remaining', { time: countdown.text }) }}
      </span>
    </header>
    <slot />
    <footer v-if="!closed" class="pending-card__actions">
      <slot name="actions" />
    </footer>
  </section>
</template>

<style scoped lang="scss">
.pending-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  background: var(--ap-bg-surface);
  border: 1px solid var(--ap-border-color);
  border-radius: 8px;

  &.is-settled {
    background: var(--ap-bg-page);
  }

  &__head {
    display: flex;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }

  &__title {
    display: flex;
    flex: 1;
    flex-wrap: wrap;
    gap: 4px 8px;
    align-items: baseline;
    min-width: 0;
    font-size: 14px;
    font-weight: 600;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
  }

  &__countdown {
    flex: none;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }

  &__actions {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    justify-content: flex-end;

    // ElButton 相邻时自带的左边距由 gap 代替
    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
