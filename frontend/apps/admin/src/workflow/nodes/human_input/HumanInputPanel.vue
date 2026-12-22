<script setup lang="ts">
import { ElForm, ElFormItem, ElInput, ElInputNumber } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import TemplateField from '../../controls/TemplateField.vue';
import type { GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import {
  HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES,
  HUMAN_INPUT_TIMEOUT_MAX_MINUTES,
  HUMAN_INPUT_TIMEOUT_MIN_MINUTES,
  HUMAN_INPUT_TITLE_MAX_LENGTH,
} from './humanInput';
import HumanInputActions from './HumanInputActions.vue';
import HumanInputFields from './HumanInputFields.vue';

/**
 * 人工输入的配置面板（admin-agent-v1.md 第 4.4 节）：标题、内容（模板）、表单字段（0–20 个，默认值可以是变量）、
 * 按钮（1–5 个，每个按钮是一个出口）、等待时长（1–10080 分钟，清空时回到 30）。
 * 每个字段改一次 emit 一个 node.config 操作，问题按 /config/… 对到字段下；disabled 时整张表单只读，也不 emit。
 */
defineOptions({ name: 'HumanInputPanel' });

const props = defineProps<NodePanelProps<'human_input'>>();

const emit = defineEmits<NodePanelEmits>();

const CONTENT = ['content'] as const;

const { t } = useI18n();
const config = computed(() => props.node.config);

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

function setTitle(value: string): void {
  apply(configOp(props.node.id, ['title'], value));
}

function setTimeoutMinutes(value: number | null | undefined): void {
  apply(configOp(props.node.id, ['timeout_minutes'], value ?? HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES));
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="human-input-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <IssueFormItem :node-id="node.id" path="/config/title" :label="t('agentNodes.fields.title')">
      <ElInput
        :model-value="config?.title ?? ''"
        :maxlength="HUMAN_INPUT_TITLE_MAX_LENGTH"
        :aria-label="t('agentNodes.fields.title')"
        @update:model-value="setTitle"
      />
    </IssueFormItem>
    <TemplateField
      :graph="graph"
      :node-id="node.id"
      :path="CONTENT"
      :label="t('agentNodes.fields.content')"
      :value="config?.content"
      multiline
      @apply="apply"
    />
    <IssueFormItem
      :node-id="node.id"
      path="/config/fields"
      :label="t('agentNodes.fields.formFields')"
    >
      <HumanInputFields :graph="graph" :node="node" @apply="apply" />
    </IssueFormItem>
    <ElFormItem :label="t('agentNodes.fields.actions')">
      <HumanInputActions :graph="graph" :node="node" @apply="apply" />
    </ElFormItem>
    <IssueFormItem
      :node-id="node.id"
      path="/config/timeout_minutes"
      :label="t('agentNodes.fields.waitMinutes')"
    >
      <ElInputNumber
        :model-value="config?.timeout_minutes ?? HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES"
        :min="HUMAN_INPUT_TIMEOUT_MIN_MINUTES"
        :max="HUMAN_INPUT_TIMEOUT_MAX_MINUTES"
        :step="1"
        step-strictly
        :value-on-clear="HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES"
        controls-position="right"
        :aria-label="t('agentNodes.fields.waitMinutes')"
        @change="setTimeoutMinutes"
      />
    </IssueFormItem>
  </ElForm>
</template>
