<script setup lang="ts">
import { ElFormItem, ElInputNumber } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { BURST_MAX } from './rateLimits';

defineOptions({ name: 'RateLimitFields' });

/**
 * 每分钟请求数、突发上限两项，清空为 null；放在父组件的网格里，各占一格。
 * defaults 是留空时实际用的值（如供应商预设的默认限流），显示在占位里。
 */
withDefaults(
  defineProps<{
    defaults?: Readonly<Record<string, number>>;
  }>(),
  { defaults: () => ({}) },
);

const rpm = defineModel<number | null>('rpm', { required: true });
const burst = defineModel<number | null>('burst', { required: true });

const { t } = useI18n();

function placeholderOf(value: number | undefined): string {
  return value === undefined ? '' : String(value);
}
</script>

<template>
  <ElFormItem :label="t('models.rateLimit.rpm')">
    <ElInputNumber
      v-model="rpm"
      name="rpm"
      :aria-label="t('models.rateLimit.rpm')"
      :placeholder="placeholderOf(defaults.rpm)"
      :min="1"
      :precision="0"
      :value-on-clear="null"
      controls-position="right"
    />
  </ElFormItem>
  <ElFormItem :label="t('models.rateLimit.burst')">
    <ElInputNumber
      v-model="burst"
      name="burst"
      :aria-label="t('models.rateLimit.burst')"
      :placeholder="placeholderOf(defaults.burst)"
      :min="1"
      :max="BURST_MAX"
      :precision="0"
      :value-on-clear="null"
      controls-position="right"
    />
  </ElFormItem>
</template>
