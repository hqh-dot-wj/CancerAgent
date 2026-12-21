<script setup lang="ts" generic="K extends string">
import { ElFormItem, ElInputNumber } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { type NumberField, type NumberRange, type NumberValues, staticRange } from './numberFields';

/**
 * 一组数值项：每项一个 ElInputNumber，范围用 min、max、step 表达。
 * range 给出某一项当前的范围（如分块策略的次序约束），默认用字段自带的 min、max；
 * 可留空的项清空后为 null，占位显示「不限」。改动时给出新对象。
 */
defineOptions({ name: 'NumberFields' });

const props = withDefaults(
  defineProps<{
    fields: readonly NumberField<K>[];
    /** 各项名称的文案键前缀：<prefix>.<key> */
    labelPrefix: string;
    range?: (values: NumberValues<K>, field: NumberField<K>) => NumberRange;
    disabled?: boolean;
  }>(),
  { range: staticRange, disabled: false },
);

const model = defineModel<NumberValues<K>>({ required: true });

const { t } = useI18n();

function update(key: K, value: number | null | undefined): void {
  model.value = { ...model.value, [key]: value ?? null };
}

function rangeOf(field: NumberField<K>): NumberRange {
  return props.range(model.value, field);
}
</script>

<template>
  <div class="number-fields">
    <ElFormItem
      v-for="field in fields"
      :key="field.key"
      :label="t(`${labelPrefix}.${field.key}`)"
      :required="!field.nullable"
    >
      <ElInputNumber
        :model-value="model[field.key]"
        :name="field.key"
        :aria-label="t(`${labelPrefix}.${field.key}`)"
        :min="rangeOf(field).min"
        :max="rangeOf(field).max"
        :step="field.step"
        :precision="field.precision"
        :value-on-clear="null"
        :placeholder="field.nullable ? t('kbBases.settings.unlimited') : undefined"
        :disabled="disabled"
        controls-position="right"
        @update:model-value="update(field.key, $event)"
      />
    </ElFormItem>
  </div>
</template>

<style scoped lang="scss">
.number-fields {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 0 16px;

  :deep(.el-input-number) {
    width: 100%;
  }
}
</style>
