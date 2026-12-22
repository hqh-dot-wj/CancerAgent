<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import { varTypeLabelKey } from '../../controls/labels';
import ValueOrRefInput from '../../controls/ValueOrRefInput.vue';
import type { ConversationVariable, Graph, ValueOrRef, VarType } from '../../dsl/types';
import {
  type Assignment,
  type AssignOp,
  assignOpChoices,
  assignValueType,
  variableType,
} from './assignments';

/**
 * 变量赋值的一行：会话变量（下拉）、操作（设为、追加、清空，追加只对数组出现）、值（ValueOrRefInput，
 * 清空时没有）。各格是一个 IssueFormItem，问题按 <pointer>/variable、/op、/value 对上。
 * 改动只 emit，怎么连带改别的字段由面板定。
 */
defineOptions({ name: 'AssignmentRow' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  /** 这一行的 JSON Pointer，如 /config/items/2 */
  pointer: string;
  item: Assignment;
  variables: readonly ConversationVariable[];
  removable: boolean;
}>();

const emit = defineEmits<{
  variable: [name: string];
  op: [op: AssignOp];
  value: [value: ValueOrRef | null];
  remove: [];
}>();

const { t } = useI18n();

const type = computed(() => variableType(props.variables, props.item.variable));
const ops = computed(() => assignOpChoices(type.value, props.item.op));
const valueType = computed(() => assignValueType(props.item.op, type.value));

function path(key: keyof Assignment): string {
  return `${props.pointer}/${key}`;
}

function typeLabel(value: VarType): string {
  return t(varTypeLabelKey(value));
}

function setVariable(name: string): void {
  if (name && name !== props.item.variable) {
    emit('variable', name);
  }
}

function setOp(op: AssignOp): void {
  if (op !== props.item.op) {
    emit('op', op);
  }
}
</script>

<template>
  <div class="assignment-row">
    <IssueFormItem class="assignment-row__variable" :node-id="nodeId" :path="path('variable')">
      <ElSelect
        :model-value="item.variable ?? ''"
        filterable
        :placeholder="t('agentLogic.assigner.variable')"
        :aria-label="t('agentLogic.assigner.variable')"
        :no-data-text="t('agentLogic.assigner.noVariables')"
        @update:model-value="setVariable"
      >
        <ElOption
          v-for="variable in variables"
          :key="variable.name"
          :value="variable.name"
          :label="variable.name"
        >
          <span class="assignment-row__option">
            <span>{{ variable.name }}</span>
            <span class="assignment-row__type">{{ typeLabel(variable.type) }}</span>
          </span>
        </ElOption>
      </ElSelect>
    </IssueFormItem>
    <IssueFormItem class="assignment-row__op" :node-id="nodeId" :path="path('op')">
      <ElSelect
        :model-value="item.op"
        :aria-label="t('agentLogic.assigner.op')"
        @update:model-value="setOp"
      >
        <ElOption
          v-for="op in ops"
          :key="op"
          :value="op"
          :label="t(`agentLogic.assigner.ops.${op}`)"
        />
      </ElSelect>
    </IssueFormItem>
    <ElButton
      class="assignment-row__remove"
      :icon="Delete"
      text
      :disabled="!removable || undefined"
      :aria-label="t('agentLogic.assigner.remove')"
      :title="t('agentLogic.assigner.remove')"
      @click="emit('remove')"
    />
    <IssueFormItem
      v-if="item.op !== 'clear'"
      class="assignment-row__value"
      :node-id="nodeId"
      :path="path('value')"
    >
      <ValueOrRefInput
        :graph="graph"
        :node-id="nodeId"
        :type="valueType"
        :model-value="item.value ?? null"
        :aria-label="t('agentLogic.assigner.value')"
        @update:model-value="emit('value', $event)"
      />
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.assignment-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 96px 32px;
  gap: 0 8px;
  align-items: start;

  & + & {
    padding-top: 12px;
    border-top: 1px solid var(--ap-border-color);
  }

  &__value {
    grid-column: 1 / span 2;
  }

  &__remove {
    margin-top: 4px;
  }

  &__option {
    display: flex;
    gap: 12px;
    justify-content: space-between;
  }

  &__type {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  :deep(.el-select) {
    width: 100%;
  }
}
</style>
