<script setup lang="ts">
import { ElFormItem, ElInputNumber } from 'element-plus';
import { computed } from 'vue';
import type { ModelCategory } from '@/api/modelHub';
import { useFieldModels } from '../shared/useFieldModels';
import {
  PRICE_PRECISION,
  PRICE_STEP,
  type PriceField,
  priceFieldsOf,
  type PricingForm,
  UNIT_SCALE_MIN,
} from './pricing';
import { usePriceLabels } from './usePriceLabels';

defineOptions({ name: 'ModelPricingFields' });

/**
 * 单价：按类别只列这一类会用到的几项（见 pricing.priceFieldsOf）。
 * 缓存输入、思考可以留空，占位显示实际按哪个价算（输入价、输出价）。新建和编辑共用。
 */
const props = defineProps<{
  category: ModelCategory | '';
}>();

const model = defineModel<PricingForm>({ required: true });

/** 请求体字段名，表单项的 name 用它，便于对照接口 */
const FIELD_NAMES: Readonly<Record<PriceField, string>> = {
  input: 'input_per_1m_cny',
  output: 'output_per_1m_cny',
  cachedInput: 'cached_input_per_1m_cny',
  reasoning: 'reasoning_per_1m_cny',
  unit: 'unit_price_cny',
};

/** 留空时实际按哪一项的价算 */
const FALLBACKS: Readonly<Partial<Record<PriceField, PriceField>>> = {
  cachedInput: 'input',
  reasoning: 'output',
};

const { fields } = useFieldModels(model);
const { priceLabel, scaleLabel } = usePriceLabels();
const shown = computed(() => priceFieldsOf(props.category));

function nullable(field: PriceField): boolean {
  return field in FALLBACKS;
}

function placeholder(field: PriceField): string | undefined {
  const fallback = FALLBACKS[field];
  return fallback ? String(model.value[fallback]) : undefined;
}
</script>

<template>
  <div class="model-pricing">
    <ElFormItem
      v-for="field in shown"
      :key="field"
      :label="priceLabel(field, category, fields.unitScale)"
    >
      <ElInputNumber
        v-model="fields[field]"
        :name="FIELD_NAMES[field]"
        :aria-label="priceLabel(field, category, fields.unitScale)"
        :min="0"
        :step="PRICE_STEP"
        :precision="PRICE_PRECISION"
        :value-on-clear="nullable(field) ? null : 0"
        :placeholder="placeholder(field)"
        controls-position="right"
      />
    </ElFormItem>
    <ElFormItem v-if="shown.includes('unit')" :label="scaleLabel(category)">
      <ElInputNumber
        v-model="fields.unitScale"
        name="unit_scale"
        :aria-label="scaleLabel(category)"
        :min="UNIT_SCALE_MIN"
        :precision="0"
        :value-on-clear="UNIT_SCALE_MIN"
        controls-position="right"
      />
    </ElFormItem>
  </div>
</template>

<style scoped lang="scss">
.model-pricing {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 12px;
}
</style>
