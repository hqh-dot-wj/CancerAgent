<script setup lang="ts">
import {
  ElForm,
  ElFormItem,
  ElInput,
  ElInputNumber,
  ElOption,
  ElSelect,
  ElSwitch,
} from 'element-plus';
import TagListInput from '@/components/common/TagListInput.vue';
import type { FieldDecl } from '@/workflow/dsl/types';
import { fieldLabel, type InputValues } from './inputForm';
import type { InputProblem } from './useDebugSession';

/**
 * 按开始节点的输入声明生成的表单（admin-agent-v1.md 第 5.4 节）：字符串用多行输入（有可选值时下拉），
 * 数字用数字框，布尔用开关，字符串数组用多值输入。字段的说明放在占位文字里；
 * 400 RUN_INPUT_INVALID 标在对应的字段下。
 */
const props = withDefaults(
  defineProps<{
    fields: readonly FieldDecl[];
    values: InputValues;
    problem?: InputProblem | null;
    disabled?: boolean;
  }>(),
  { problem: null, disabled: false },
);

// 按字段发出改动，由持有值的一方合并：整份 v-model 在同一轮里连改几个字段时，后一次会盖掉前一次
const emit = defineEmits<{ update: [name: string, value: unknown] }>();

const MAX_ROWS = 6;
const AUTOSIZE = { minRows: 1, maxRows: MAX_ROWS };
// 字符串数组没有声明上限，多值输入要给一个
const LIST_MAX_ITEMS = 100;
const LIST_ITEM_MAX_LENGTH = 1000;

function set(name: string, value: unknown): void {
  emit('update', name, value);
}

function textOf(name: string): string {
  const value = props.values[name];
  return typeof value === 'string' ? value : '';
}

function numberOf(name: string): number | undefined {
  const value = props.values[name];
  return typeof value === 'number' ? value : undefined;
}

function listOf(name: string): string[] {
  const value = props.values[name];
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === 'string')
    : [];
}

function errorOf(name: string): string {
  return props.problem?.field === name ? props.problem.message : '';
}

function hasOptions(field: FieldDecl): boolean {
  return (field.options ?? []).length > 0;
}
</script>

<template>
  <ElForm class="input-fields" label-position="top" :disabled="disabled" @submit.prevent>
    <ElFormItem
      v-for="field in fields"
      :key="field.name"
      :label="fieldLabel(field)"
      :required="field.required"
      :error="errorOf(field.name)"
    >
      <ElInputNumber
        v-if="field.type === 'number'"
        :model-value="numberOf(field.name)"
        :name="field.name"
        :placeholder="field.description"
        controls-position="right"
        @update:model-value="(value) => set(field.name, value ?? null)"
      />
      <ElSwitch
        v-else-if="field.type === 'boolean'"
        :model-value="values[field.name] === true"
        :name="field.name"
        :aria-label="fieldLabel(field)"
        @update:model-value="(value) => set(field.name, value === true)"
      />
      <TagListInput
        v-else-if="field.type === 'array[string]'"
        :model-value="listOf(field.name)"
        :name="field.name"
        :max="LIST_MAX_ITEMS"
        :max-length="LIST_ITEM_MAX_LENGTH"
        :placeholder="field.description"
        :disabled="disabled"
        @update:model-value="(value) => set(field.name, value)"
      />
      <ElSelect
        v-else-if="hasOptions(field)"
        :model-value="textOf(field.name)"
        :name="field.name"
        :placeholder="field.description"
        clearable
        @update:model-value="(value) => set(field.name, typeof value === 'string' ? value : '')"
      >
        <ElOption v-for="option in field.options" :key="option" :label="option" :value="option" />
      </ElSelect>
      <ElInput
        v-else
        :model-value="textOf(field.name)"
        type="textarea"
        :name="field.name"
        :autosize="AUTOSIZE"
        :maxlength="field.max_length ?? undefined"
        :placeholder="field.description"
        @update:model-value="(value) => set(field.name, value)"
      />
    </ElFormItem>
  </ElForm>
</template>

<style scoped lang="scss">
.input-fields {
  :deep(.el-form-item) {
    margin-bottom: 16px;
  }

  :deep(.el-input-number),
  :deep(.el-select) {
    width: 100%;
  }
}
</style>
