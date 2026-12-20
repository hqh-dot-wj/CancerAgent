<script setup lang="ts">
import { ElTag } from 'element-plus';
import type { StatusTone } from './types';

/**
 * 状态标签：颜色 + 短词（「正常」「已停用」「已锁定」），不加解释句。
 * @example <StatusTag tone="success" :label="t('iam.users.status.active')" />
 */
withDefaults(
  defineProps<{
    /** 颜色：success 正常 / warning 需留意 / danger 异常 / info 中性或停用 / primary 强调 */
    tone?: StatusTone;
    /** 短词；也可以写在默认插槽里 */
    label?: string;
  }>(),
  { tone: 'info', label: '' },
);

defineSlots<{
  default?: () => unknown;
}>();
</script>

<template>
  <ElTag :type="tone" size="small" disable-transitions>
    <slot>{{ label }}</slot>
  </ElTag>
</template>
