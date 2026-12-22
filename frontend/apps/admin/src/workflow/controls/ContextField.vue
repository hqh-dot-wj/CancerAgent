<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { GraphOp } from '../dsl/graph';
import type { ScopeVariable } from '../dsl/scope';
import type { Graph, Ref as VarRef, VarType } from '../dsl/types';
import { configOp } from './fieldPath';
import IssueFormItem from './IssueFormItem.vue';
import VariableSelect from './VariableSelect.vue';

/**
 * 「资料」（config.context，智能体、大模型节点）：引用一个上游知识检索的 result，放进资料区。
 * 变量选择器只列知识检索节点的 result：别的 array[object]（如智能体的 citations）后端报
 * REF_TYPE_MISMATCH（app/agent/validation/refs.py）。清除时为 null。
 */
defineOptions({ name: 'ContextField' });

const props = withDefaults(
  defineProps<{
    graph: Graph;
    nodeId: string;
    value?: VarRef | null;
  }>(),
  { value: null },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const CONTEXT_TYPES: readonly VarType[] = ['array[object]'];
const RETRIEVAL_RESULT = 'result';

const { t } = useI18n();

const retrievals = computed(
  () =>
    new Set(
      (props.graph.nodes ?? [])
        .filter((node) => node.type === 'knowledge_retrieval')
        .map((node) => node.id),
    ),
);

function isRetrievalResult(variable: ScopeVariable): boolean {
  return retrievals.value.has(variable.namespace) && variable.name === RETRIEVAL_RESULT;
}

function set(value: VarRef | null): void {
  emit('apply', configOp(props.nodeId, ['context'], value));
}
</script>

<template>
  <IssueFormItem :node-id="nodeId" path="/config/context" :label="t('agentNodes.fields.context')">
    <VariableSelect
      :model-value="value"
      :graph="graph"
      :node-id="nodeId"
      :types="CONTEXT_TYPES"
      :accept="isRetrievalResult"
      :aria-label="t('agentNodes.fields.context')"
      @update:model-value="set"
    />
  </IssueFormItem>
</template>
