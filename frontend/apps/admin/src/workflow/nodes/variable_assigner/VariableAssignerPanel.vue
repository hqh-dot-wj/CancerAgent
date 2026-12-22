<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElForm } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { Graph, NodeOf, ValueOrRef } from '../../dsl/types';
import AssignmentRow from './AssignmentRow.vue';
import {
  ASSIGNMENTS_MAX,
  ASSIGNMENTS_MIN,
  type AssignOp,
  assignmentsOf,
  conversationVariables,
  newAssignment,
  variableType,
  withAssignOp,
  withVariable,
} from './assignments';

/**
 * 变量赋值的配置面板（admin-agent-v1.md 第 4.4 节）：每行一个会话变量、一个操作、一个值，1–20 行。
 * - 改值只 emit 这一格（items/<下标>/value）；换变量、操作时整行换掉（值的类型变了就清空，清空时去掉值）；
 * - 增删行 emit 整个 items；行按下标作 key，问题路径不变；
 * - disabled 时整张表单只读，也不 emit。
 */
defineOptions({ name: 'VariableAssignerPanel' });

const props = defineProps<{
  graph: Graph;
  node: NodeOf<'variable_assigner'>;
  disabled: boolean;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const items = computed(() => assignmentsOf(props.node));
const variables = computed(() => conversationVariables(props.graph));
const full = computed(() => items.value.length >= ASSIGNMENTS_MAX);
const removable = computed(() => items.value.length > ASSIGNMENTS_MIN);

function set(path: ConfigPath, value: unknown): void {
  if (!props.disabled) {
    emit('apply', configOp(props.node.id, ['items', ...path], value));
  }
}

function add(): void {
  set([], [...items.value, newAssignment()]);
}

function remove(index: number): void {
  set(
    [],
    items.value.filter((_, at) => at !== index),
  );
}

function setVariable(index: number, name: string): void {
  const item = items.value[index];
  if (item) {
    const from = variableType(variables.value, item.variable);
    set([index], withVariable(item, name, from, variableType(variables.value, name)));
  }
}

function setOp(index: number, op: AssignOp): void {
  const item = items.value[index];
  if (item) {
    set([index], withAssignOp(item, op, variableType(variables.value, item.variable)));
  }
}

function setValue(index: number, value: ValueOrRef | null): void {
  set([index, 'value'], value);
}
</script>

<template>
  <ElForm class="variable-assigner-panel" label-position="top" :disabled="disabled" @submit.prevent>
    <AssignmentRow
      v-for="(item, index) in items"
      :key="index"
      :graph="graph"
      :node-id="node.id"
      :pointer="`/config/items/${index}`"
      :item="item"
      :variables="variables"
      :removable="removable"
      @variable="setVariable(index, $event)"
      @op="setOp(index, $event)"
      @value="setValue(index, $event)"
      @remove="remove(index)"
    />
    <p v-if="items.length === 0" class="variable-assigner-panel__empty">
      {{ t('agentLogic.assigner.empty') }}
    </p>
    <IssueFormItem :node-id="node.id" path="/config/items">
      <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
        {{ t('agentLogic.assigner.add') }}
      </ElButton>
    </IssueFormItem>
  </ElForm>
</template>

<style scoped lang="scss">
.variable-assigner-panel {
  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }
}
</style>
