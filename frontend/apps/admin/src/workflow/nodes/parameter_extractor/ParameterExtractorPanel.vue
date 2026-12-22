<script setup lang="ts">
import { ElForm } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import FieldDeclEditor from '../../controls/FieldDeclEditor.vue';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import ModelField from '../../controls/ModelField.vue';
import TemplateField from '../../controls/TemplateField.vue';
import type { GraphOp } from '../../dsl/graph';
import type { Graph, NodeOf } from '../../dsl/types';
import {
  PARAMETER_NAME_PREFIX,
  PARAMETER_RESERVED_NAMES,
  PARAMETER_TYPES,
  PARAMETERS_BASE,
  PARAMETERS_MAX,
  PARAMETERS_MIN,
} from './parameters';

/**
 * 参数提取的配置面板（admin-agent-v1.md 第 4.4 节）：模型（不带备用模型）、查询、参数（字段声明，1–20 个，
 * 类型限定）、补充说明（只能引用 sys.*）。每个字段改一次 emit 一个 node.config 操作，问题按 /config/… 对到
 * 字段下；disabled 时整张表单只读，也不 emit。
 */
defineOptions({ name: 'ParameterExtractorPanel' });

const props = defineProps<{
  graph: Graph;
  node: NodeOf<'parameter_extractor'>;
  disabled: boolean;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const config = computed(() => props.node.config);

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}
</script>

<template>
  <ElForm
    class="parameter-extractor-panel"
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
    <IssueFormItem
      :node-id="node.id"
      path="/config/parameters"
      :label="t('agentLogic.fields.parameters')"
    >
      <FieldDeclEditor
        :node-id="node.id"
        :base="PARAMETERS_BASE"
        :fields="config?.parameters ?? []"
        :types="PARAMETER_TYPES"
        :reserved="PARAMETER_RESERVED_NAMES"
        :max="PARAMETERS_MAX"
        :min="PARAMETERS_MIN"
        :name-prefix="PARAMETER_NAME_PREFIX"
        @apply="apply"
      />
    </IssueFormItem>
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
  </ElForm>
</template>
