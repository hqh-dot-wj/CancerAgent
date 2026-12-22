<script setup lang="ts">
import { ElInput, ElInputNumber, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ConstValue, VarType } from '../dsl/types';
import { defaultFits, FIELD_OPTIONS_MAX } from './fieldDecl';

/**
 * 字段声明的默认值（常量），按类型给控件：文本（有可选值时从里面选）、数字、是否、文本列表。
 * 清空时为 null（没有默认值）。其余类型不能在表格里填默认值，不渲染。
 */
defineOptions({ name: 'FieldDefaultInput' });

const props = withDefaults(
  defineProps<{
    type: VarType;
    modelValue: ConstValue | null | undefined;
    options?: readonly string[];
    maxLength?: number | null;
    ariaLabel?: string;
  }>(),
  { options: () => [], maxLength: null, ariaLabel: undefined },
);

const emit = defineEmits<{ 'update:modelValue': [value: ConstValue | null] }>();

const { t } = useI18n();

/** 和类型对不上的旧值不显示（换类型时已清掉，这里防一手手写的图） */
const value = computed(() => {
  const current = props.modelValue?.value;
  return defaultFits(current, props.type) ? current : null;
});

const text = computed(() => (typeof value.value === 'string' ? value.value : ''));
const number = computed(() => (typeof value.value === 'number' ? value.value : null));
const list = computed(() => (Array.isArray(value.value) ? (value.value as string[]) : []));
const flag = computed(() => (typeof value.value === 'boolean' ? value.value : undefined));

function set(next: unknown): void {
  const empty = next === null || next === undefined || next === '';
  const emptyList = Array.isArray(next) && next.length === 0;
  emit('update:modelValue', empty || emptyList ? null : { value: next });
}
</script>

<template>
  <ElSelect
    v-if="type === 'string' && options.length > 0"
    :model-value="text"
    clearable
    :placeholder="''"
    :aria-label="ariaLabel"
    @update:model-value="set"
  >
    <ElOption v-for="option in options" :key="option" :value="option" :label="option" />
  </ElSelect>
  <ElInput
    v-else-if="type === 'string'"
    :model-value="text"
    clearable
    :maxlength="maxLength ?? undefined"
    :aria-label="ariaLabel"
    @update:model-value="set"
  />
  <ElInputNumber
    v-else-if="type === 'number'"
    :model-value="number"
    :value-on-clear="null"
    controls-position="right"
    :aria-label="ariaLabel"
    @change="set"
  />
  <ElSelect
    v-else-if="type === 'boolean'"
    :model-value="flag"
    clearable
    :placeholder="''"
    :aria-label="ariaLabel"
    @update:model-value="set"
  >
    <ElOption :value="true" :label="t('agentNodes.fieldDecl.boolTrue')" />
    <ElOption :value="false" :label="t('agentNodes.fieldDecl.boolFalse')" />
  </ElSelect>
  <ElSelect
    v-else-if="type === 'array[string]'"
    :model-value="list"
    multiple
    filterable
    allow-create
    default-first-option
    collapse-tags
    collapse-tags-tooltip
    :reserve-keyword="false"
    :multiple-limit="FIELD_OPTIONS_MAX"
    :placeholder="''"
    :aria-label="ariaLabel"
    @update:model-value="set"
  />
</template>
