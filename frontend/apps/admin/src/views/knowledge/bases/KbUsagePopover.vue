<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElPopover } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KbUsageOut } from '@/api/knowledge';
import { formatCny } from '../documents/reportItems';
import { rowsTotal, usageRows } from './useKbUsage';

/**
 * 花费读数：指标名 + 合计；悬停或聚焦时按用途列出花费和调用次数（构成）。
 * 给了 exclude 时合计只算剩下的用途；没有数据（加载中、失败）时显示占位符。
 */
defineOptions({ name: 'KbUsagePopover' });

const props = withDefaults(
  defineProps<{
    label: string;
    usage?: KbUsageOut;
    exclude?: readonly string[];
  }>(),
  { usage: undefined, exclude: () => [] },
);

const POPOVER_WIDTH = 280;
const PURPOSES = 'kbBases.usage.purposes';

const { t, te } = useI18n();
const translator = { t: (key: string, named: Record<string, unknown>) => t(key, named) };

const rows = computed(() => usageRows(props.usage, props.exclude));
const total = computed(() => {
  if (!props.usage) {
    return EMPTY_VALUE;
  }
  const amount = props.exclude.length > 0 ? rowsTotal(rows.value) : props.usage.cost_cny;
  return formatCny(amount, translator);
});

/** 用途名：键与 purpose 值一致；没有文案的原样显示，空为「未标注」 */
function purposeLabel(purpose: string | null): string {
  if (!purpose) {
    return t('kbBases.usage.unlabeled');
  }
  const key = `${PURPOSES}.${purpose}`;
  return te(key) ? t(key) : purpose;
}
</script>

<template>
  <ElPopover
    trigger="hover"
    placement="bottom-start"
    :width="POPOVER_WIDTH"
    :disabled="rows.length === 0"
  >
    <template #reference>
      <span class="kb-usage" :class="{ 'is-explained': rows.length > 0 }" tabindex="0">
        <span class="kb-usage__label">{{ label }}</span>
        <span class="kb-usage__value">{{ total }}</span>
      </span>
    </template>
    <ul class="kb-usage__rows">
      <li v-for="row in rows" :key="row.purpose ?? ''" class="kb-usage__row">
        <span class="kb-usage__purpose">{{ purposeLabel(row.purpose) }}</span>
        <span class="kb-usage__cost">{{ formatCny(row.costCny, translator) }}</span>
        <span class="kb-usage__calls">{{ t('kbBases.usage.calls', { n: row.calls }) }}</span>
      </li>
    </ul>
  </ElPopover>
</template>

<style scoped lang="scss">
.kb-usage {
  display: inline-flex;
  gap: 6px;
  align-items: baseline;

  &.is-explained {
    cursor: help;
  }

  &__label {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__value {
    font-size: 14px;
    font-weight: 500;
    color: var(--ap-text-primary);
  }

  &__rows {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 0;
    margin: 0;
    list-style: none;
  }

  &__row {
    display: grid;
    grid-template-columns: 1fr auto auto;
    gap: 12px;
    font-size: 13px;
    font-variant-numeric: tabular-nums;
  }

  &__calls {
    color: var(--ap-text-secondary);
  }
}
</style>
