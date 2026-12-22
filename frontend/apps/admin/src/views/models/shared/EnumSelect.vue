<script setup lang="ts" generic="V extends string">
import { ElOption, ElSelect } from 'element-plus';
import { useI18n } from 'vue-i18n';

defineOptions({ name: 'EnumSelect' });

/**
 * 枚举下拉：选项按 options 的顺序列出，文案取 <labelPrefix>.<值>。
 * 空串表示没选（V 要含空串）；clearable 时清空回到空串。class 等透传给 ElSelect。
 */
const props = withDefaults(
  defineProps<{
    options: readonly V[];
    /** 如 models.protocol */
    labelPrefix: string;
    /** 读屏用的名称，同表单项的标题 */
    label: string;
    /** 列出但不能选的值 */
    disabledOptions?: readonly V[];
    clearable?: boolean;
    placeholder?: string;
  }>(),
  { disabledOptions: () => [], clearable: false, placeholder: '' },
);

const model = defineModel<V>({ required: true });

const { t } = useI18n();

function update(value: unknown): void {
  const picked = props.options.find((option) => option === value);
  if (picked !== undefined) {
    model.value = picked;
  } else if (props.clearable) {
    model.value = '' as V;
  }
}
</script>

<template>
  <ElSelect
    :model-value="model"
    :placeholder="placeholder"
    :aria-label="label"
    :clearable="clearable"
    value-on-clear=""
    @update:model-value="update"
  >
    <ElOption
      v-for="value in options"
      :key="value"
      :value="value"
      :label="t(`${labelPrefix}.${value}`)"
      :disabled="disabledOptions.includes(value)"
    />
  </ElSelect>
</template>
