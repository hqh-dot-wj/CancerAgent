<script setup lang="ts">
import { ElInputNumber, ElRadio, ElRadioGroup } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { FIELD_DECL_MAX, OUTPUT_TOKENS } from '../../controls/bounds';
import FieldDeclEditor from '../../controls/FieldDeclEditor.vue';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { FieldDecl, NodeConfigOf, VarType } from '../../dsl/types';

/**
 * 大模型节点的「输出」一组：输出格式（文本、JSON），JSON 时声明字段（每个字段一个同名输出，
 * 类型、保留名同后端 LLM_JSON_FIELD_TYPES、LLM_JSON_RESERVED_NAMES，最多 20 个），最大输出 token。
 * 从 JSON 换回文本再换回来时，恢复之前声明的字段。
 */
defineOptions({ name: 'LlmOutputFields' });

type Format = NonNullable<NodeConfigOf<'llm'>['response_format']>['kind'];

const props = defineProps<{ nodeId: string; config: NodeConfigOf<'llm'> }>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const FORMATS: readonly Format[] = ['text', 'json'];
const FIELDS_BASE: ConfigPath = ['response_format', 'fields'];
const JSON_FIELD_TYPES: readonly VarType[] = [
  'string',
  'number',
  'boolean',
  'array[string]',
  'array[number]',
  'object',
];
const RESERVED: readonly string[] = ['text'];

const { t } = useI18n();
const format = computed<Format>(() => props.config.response_format?.kind ?? 'text');
const fields = computed<readonly FieldDecl[]>(() => {
  const response = props.config.response_format;
  return response?.kind === 'json' ? (response.fields ?? []) : [];
});

const lastFields = ref<readonly FieldDecl[]>(fields.value);
watch(fields, (value) => {
  if (value.length > 0) {
    lastFields.value = value;
  }
});

function setFormat(value: unknown): void {
  const next = FORMATS.find((item) => item === value);
  if (!next || next === format.value) {
    return;
  }
  const response = next === 'json' ? { kind: next, fields: [...lastFields.value] } : { kind: next };
  emit('apply', configOp(props.nodeId, ['response_format'], response));
}

function setMaxTokens(value: number | null | undefined): void {
  emit('apply', configOp(props.nodeId, ['max_output_tokens'], value ?? OUTPUT_TOKENS.fallback));
}
</script>

<template>
  <IssueFormItem
    :node-id="nodeId"
    path="/config/response_format"
    :label="t('agentNodes.fields.responseFormat')"
  >
    <ElRadioGroup :model-value="format" @update:model-value="setFormat">
      <ElRadio v-for="item in FORMATS" :key="item" :value="item">
        {{ t(`agentNodes.formats.${item}`) }}
      </ElRadio>
    </ElRadioGroup>
  </IssueFormItem>
  <IssueFormItem v-if="format === 'json'" :node-id="nodeId" path="/config/response_format/fields">
    <FieldDeclEditor
      :node-id="nodeId"
      :base="FIELDS_BASE"
      :fields="fields"
      :types="JSON_FIELD_TYPES"
      :reserved="RESERVED"
      :max="FIELD_DECL_MAX"
      @apply="emit('apply', $event)"
    />
  </IssueFormItem>
  <IssueFormItem
    :node-id="nodeId"
    path="/config/max_output_tokens"
    :label="t('agentNodes.fields.maxOutputTokens')"
  >
    <ElInputNumber
      :model-value="config.max_output_tokens ?? OUTPUT_TOKENS.fallback"
      :min="OUTPUT_TOKENS.min"
      :max="OUTPUT_TOKENS.max"
      :step="OUTPUT_TOKENS.step"
      :precision="0"
      :value-on-clear="OUTPUT_TOKENS.fallback"
      :aria-label="t('agentNodes.fields.maxOutputTokens')"
      controls-position="right"
      @change="setMaxTokens"
    />
  </IssueFormItem>
</template>
