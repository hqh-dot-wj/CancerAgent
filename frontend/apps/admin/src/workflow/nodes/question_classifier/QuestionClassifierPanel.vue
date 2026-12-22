<script setup lang="ts">
import { ElForm, ElFormItem } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import HistoryTurnsField from '../../controls/HistoryTurnsField.vue';
import ModelField from '../../controls/ModelField.vue';
import TemplateField from '../../controls/TemplateField.vue';
import type { GraphOp } from '../../dsl/graph';
import type { Graph, NodeOf } from '../../dsl/types';
import ClassList from './ClassList.vue';

/**
 * 问题分类的配置面板（admin-agent-v1.md 第 4.4 节）：模型（不带备用模型）、查询、类别（2–20 个，可拖动排序）、
 * 补充说明（只能引用 sys.*）、带上最近几轮（只有对话型）。每个字段改一次 emit 一个 node.config 操作，
 * 问题按 /config/… 对到字段下；disabled 时整张表单只读，也不 emit。
 */
defineOptions({ name: 'QuestionClassifierPanel' });

const props = defineProps<{
  graph: Graph;
  node: NodeOf<'question_classifier'>;
  disabled: boolean;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const config = computed(() => props.node.config);
const chat = computed(() => props.graph.kind === 'chat');

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}
</script>

<template>
  <ElForm
    class="question-classifier-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <ModelField :node-id="node.id" :model="config?.model" @apply="apply" />
    <TemplateField
      :graph="graph"
      :node-id="node.id"
      :path="['query']"
      :label="t('agentLogic.fields.query')"
      :value="config?.query"
      @apply="apply"
    />
    <ElFormItem :label="t('agentLogic.fields.classes')">
      <ClassList :graph="graph" :node="node" @apply="apply" />
    </ElFormItem>
    <TemplateField
      :graph="graph"
      :node-id="node.id"
      :path="['instruction']"
      :label="t('agentLogic.fields.instruction')"
      :value="config?.instruction"
      multiline
      trusted-only
      @apply="apply"
    />
    <HistoryTurnsField
      v-if="chat"
      :node-id="node.id"
      :value="config?.history_turns"
      @apply="apply"
    />
  </ElForm>
</template>
