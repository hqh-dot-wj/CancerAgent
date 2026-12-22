<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type {
  CompareOp,
  ConditionItem,
  Graph,
  Ref as VariableRef,
  ValueOrRef,
  VarType,
} from '../dsl/types';
import { expectedRight, hasRight, operatorChoices } from './conditionRules';
import IssueFormItem from './IssueFormItem.vue';
import { operatorLabelKey } from './labels';
import ValueOrRefInput from './ValueOrRefInput.vue';
import VariableSelect from './VariableSelect.vue';

/**
 * 条件编辑器里的一行比较（ConditionEditor 用）：左边的变量、运算符、右边的值，各是一个 IssueFormItem，
 * 问题按 <pointer>/left、/op、/right 对上。左边可以清除（emit null）；运算符只列左边类型能用的，没选左边时不能选；
 * 没有右边的运算符（为空、不为空、为真、为假）不显示右边。改动只 emit，怎么连带改别的字段由 ConditionEditor 定。
 */
defineOptions({ name: 'ConditionRow' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  /** 这一行的 JSON Pointer，如 /config/cases/0/condition/items/1 */
  pointer: string;
  item: ConditionItem;
  /** 左边的类型；没选或推不出来时为 null */
  leftType: VarType | null;
  removable: boolean;
}>();

const emit = defineEmits<{
  left: [ref: VariableRef | null];
  op: [op: CompareOp];
  right: [value: ValueOrRef | null];
  remove: [];
}>();

const { t } = useI18n();

const operators = computed(() => operatorChoices(props.leftType, props.item.op));
const showRight = computed(() => hasRight(props.item.op));
const rightKind = computed(() => expectedRight(props.item.op, props.leftType));

function path(key: string): string {
  return `${props.pointer}/${key}`;
}

function setOp(value: CompareOp | ''): void {
  if (value) {
    emit('op', value);
  }
}
</script>

<template>
  <div class="condition-row">
    <IssueFormItem class="condition-row__left" :node-id="nodeId" :path="path('left')">
      <VariableSelect
        :model-value="item.left ?? null"
        :graph="graph"
        :node-id="nodeId"
        :placeholder="t('agentLogic.condition.left')"
        :aria-label="t('agentLogic.condition.left')"
        @update:model-value="emit('left', $event)"
      />
    </IssueFormItem>
    <IssueFormItem class="condition-row__op" :node-id="nodeId" :path="path('op')">
      <ElSelect
        :model-value="item.op ?? ''"
        :disabled="!item.left || undefined"
        :placeholder="t('agentLogic.condition.operator')"
        :aria-label="t('agentLogic.condition.operator')"
        @update:model-value="setOp"
      >
        <ElOption v-for="op in operators" :key="op" :value="op" :label="t(operatorLabelKey(op))" />
      </ElSelect>
    </IssueFormItem>
    <ElButton
      class="condition-row__remove"
      :icon="Delete"
      text
      :disabled="!removable || undefined"
      :aria-label="t('agentLogic.condition.remove')"
      :title="t('agentLogic.condition.remove')"
      @click="emit('remove')"
    />
    <IssueFormItem
      v-if="showRight"
      class="condition-row__right"
      :node-id="nodeId"
      :path="path('right')"
    >
      <ValueOrRefInput
        :graph="graph"
        :node-id="nodeId"
        :type="rightKind"
        :model-value="item.right ?? null"
        :aria-label="t('agentLogic.condition.value')"
        @update:model-value="emit('right', $event)"
      />
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.condition-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 112px 32px;
  gap: 0 8px;
  align-items: start;

  &__right {
    grid-column: 1 / span 2;
  }

  &__remove {
    margin-top: 4px;
  }

  :deep(.el-select) {
    width: 100%;
  }
}
</style>
