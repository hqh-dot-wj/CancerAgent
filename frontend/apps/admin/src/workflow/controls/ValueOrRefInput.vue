<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { type Graph, isRef, type ValueOrRef, type VarType } from '../dsl/types';
import FieldDefaultInput from './FieldDefaultInput.vue';
import { constantType, refTypes } from './valueOrRef';
import ValueOrRefToggle from './ValueOrRefToggle.vue';
import VariableSelect from './VariableSelect.vue';

/**
 * 取值输入（admin-agent-v1.md 第 4.5 节），对应 DSL 的 ValueOrRef：{value: 常量} 或 {ref: [命名空间, 名字]}。
 * - 常量按 type 给控件（文本框、数字框、是否、文本列表），旁边的 {x} 点开变量选择器，选中后换成变量；
 * - 是变量时显示「节点名 / 变量名」（VariableSelect），旁边高亮的 {x} 换回常量（清空）；
 * - 对象、文件和别的数组没有常量控件，只能选变量；
 * - type 推不出来（null）时按已填的常量本身给控件，变量不按类型过滤。
 * 清空时 emit null（同没填），由发布校验报必填。只读跟着所在 ElForm 的 disabled。
 */
defineOptions({ name: 'ValueOrRefInput' });

const props = withDefaults(
  defineProps<{
    graph: Graph;
    nodeId: string;
    /** 这个位置要求的类型；推不出来时为 null */
    type: VarType | null;
    modelValue?: ValueOrRef | null;
    ariaLabel?: string;
  }>(),
  { modelValue: null, ariaLabel: undefined },
);

const emit = defineEmits<{ 'update:modelValue': [value: ValueOrRef | null] }>();

const { t } = useI18n();

const variable = computed(() => (isRef(props.modelValue) ? props.modelValue : null));
const constant = computed(() => (isRef(props.modelValue) ? null : (props.modelValue ?? null)));
/** 常量用哪种控件；为 null 时只能选变量 */
const constType = computed(() => constantType(props.type, constant.value?.value));
const types = computed(() => refTypes(props.type));
const usesVariable = computed(() => variable.value !== null || constType.value === null);

function update(value: ValueOrRef | null): void {
  emit('update:modelValue', value);
}
</script>

<template>
  <div class="value-or-ref">
    <VariableSelect
      v-if="usesVariable"
      class="value-or-ref__main"
      :model-value="variable"
      :graph="graph"
      :node-id="nodeId"
      :types="types"
      :placeholder="t('agentLogic.value.variable')"
      :aria-label="ariaLabel"
      @update:model-value="update"
    />
    <FieldDefaultInput
      v-else-if="constType"
      class="value-or-ref__main"
      :type="constType"
      :model-value="constant"
      :aria-label="ariaLabel"
      @update:model-value="update"
    />
    <ValueOrRefToggle
      v-if="constType"
      :graph="graph"
      :node-id="nodeId"
      :types="types"
      :active="usesVariable"
      @pick="update"
      @constant="update(null)"
    />
  </div>
</template>

<style scoped lang="scss">
.value-or-ref {
  display: flex;
  gap: 4px;
  align-items: center;
  width: 100%;

  &__main {
    flex: 1;
    min-width: 0;
  }

  :deep(.el-input-number),
  :deep(.el-select) {
    flex: 1;
    width: auto;
    min-width: 0;
  }
}
</style>
