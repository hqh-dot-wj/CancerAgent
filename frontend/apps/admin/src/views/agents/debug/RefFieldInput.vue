<script setup lang="ts">
import { ElInput, ElInputNumber, ElSwitch } from 'element-plus';
import type { RefField } from './singleNodeForm';

/**
 * 单节点试跑弹窗里的一项输入（admin-agent-v1.md 第 5.6 节）：字符串用多行输入，数字用数字框，布尔用开关，
 * 对象、数组等用 JSON 文本框（等宽字体）。按项发出改动，由弹窗合并、校验。
 */
defineProps<{
  field: RefField;
  /** text 是字符串，number 是数字或 null，boolean 是布尔，json 是 JSON 原文 */
  value: unknown;
  label: string;
}>();

const emit = defineEmits<{ update: [value: unknown] }>();

const TEXT_MAX_ROWS = 6;
const JSON_MIN_ROWS = 3;
const JSON_MAX_ROWS = 12;
const TEXT_AUTOSIZE = { minRows: 1, maxRows: TEXT_MAX_ROWS };
const JSON_AUTOSIZE = { minRows: JSON_MIN_ROWS, maxRows: JSON_MAX_ROWS };
</script>

<template>
  <ElInputNumber
    v-if="field.kind === 'number'"
    class="ref-field"
    :model-value="typeof value === 'number' ? value : undefined"
    :name="field.ref"
    :aria-label="label"
    controls-position="right"
    @update:model-value="(next) => emit('update', next ?? null)"
  />
  <ElSwitch
    v-else-if="field.kind === 'boolean'"
    :model-value="value === true"
    :name="field.ref"
    :aria-label="label"
    @update:model-value="(next) => emit('update', next === true)"
  />
  <ElInput
    v-else
    class="ref-field"
    :class="{ 'is-json': field.kind === 'json' }"
    :model-value="typeof value === 'string' ? value : ''"
    type="textarea"
    :name="field.ref"
    :aria-label="label"
    :autosize="field.kind === 'json' ? JSON_AUTOSIZE : TEXT_AUTOSIZE"
    @update:model-value="(next) => emit('update', next)"
  />
</template>

<style scoped lang="scss">
.ref-field {
  width: 100%;

  &.is-json :deep(.el-textarea__inner) {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }
}
</style>
