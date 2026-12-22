<script setup lang="ts">
import { ElFormItem, ElRadioButton, ElRadioGroup } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { configOp } from '../../controls/fieldPath';
import TemplateField from '../../controls/TemplateField.vue';
import type { GraphOp } from '../../dsl/graph';
import type { Graph } from '../../dsl/types';
import HttpPairs from './HttpPairs.vue';
import { HTTP_BODY_KINDS, type HttpBody, type HttpBodyKind } from './httpRequest';

/**
 * HTTP 请求的请求体（admin-agent-v1.md 第 4.4 节）：单选「无」「JSON」「表单」「文本」。
 * JSON 和文本是模板（body/content），表单是名值对（body/form，最多 20 行）；换类型只改 kind，
 * 写过的内容留着，换回来还在（后端只按 kind 取用）。
 */
defineOptions({ name: 'HttpBodyField' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  body?: HttpBody;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const CONTENT = ['body', 'content'] as const;
const FORM = ['body', 'form'] as const;

const { t } = useI18n();
const kind = computed<HttpBodyKind>(() => props.body?.kind ?? 'none');
const usesContent = computed(() => kind.value === 'json' || kind.value === 'text');

function setKind(value: unknown): void {
  const next = HTTP_BODY_KINDS.find((item) => item === value);
  if (next && next !== kind.value) {
    emit('apply', configOp(props.nodeId, ['body', 'kind'], next));
  }
}
</script>

<template>
  <ElFormItem :label="t('agentNodes.fields.body')">
    <ElRadioGroup
      :model-value="kind"
      :aria-label="t('agentNodes.fields.body')"
      @update:model-value="setKind"
    >
      <ElRadioButton v-for="item in HTTP_BODY_KINDS" :key="item" :value="item">
        {{ t(`agentNodes.http.bodyKinds.${item}`) }}
      </ElRadioButton>
    </ElRadioGroup>
  </ElFormItem>
  <TemplateField
    v-if="usesContent"
    :key="kind"
    :graph="graph"
    :node-id="nodeId"
    :path="CONTENT"
    :label="t(`agentNodes.http.bodyKinds.${kind}`)"
    :value="body?.content"
    multiline
    @apply="emit('apply', $event)"
  />
  <ElFormItem v-else-if="kind === 'form'" :label="t('agentNodes.http.bodyKinds.form')">
    <HttpPairs
      :graph="graph"
      :node-id="nodeId"
      :base="FORM"
      :pairs="body?.form ?? []"
      @apply="emit('apply', $event)"
    />
  </ElFormItem>
</template>
