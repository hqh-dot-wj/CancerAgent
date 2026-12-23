<script setup lang="ts">
import { ElForm, ElInputNumber } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import CodeField from '@/components/code/CodeField.vue';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import {
  CODE_MAX_LENGTH,
  CODE_TIMEOUT_DEFAULT_SECONDS,
  CODE_TIMEOUT_MAX_SECONDS,
  CODE_TIMEOUT_MIN_SECONDS,
  timeoutMsOf,
  timeoutSeconds,
} from './code';
import CodeInputs from './CodeInputs.vue';
import CodeOutputs from './CodeOutputs.vue';

/**
 * 代码节点的配置面板（executor-v1.md 11.1）：代码（CodeMirror 的 Python 模式，可以放大编辑）、
 * 输入（参数名 + 取值，0–20 个）、输出（输出名 + 类型，0–20 个）、超时（1–300 秒，存成 timeout_ms，
 * 清空时回到 30 秒）。前端不检查语法，也不读 main 的签名。错误策略那一组由 Inspector 接在后面。
 * 每个字段改一次 emit 一个 node.config 操作，问题按 /config/… 对到字段下；disabled 时整张表单只读，也不 emit。
 */
defineOptions({ name: 'CodePanel' });

const props = defineProps<NodePanelProps<'code'>>();

const emit = defineEmits<NodePanelEmits>();

const TIMEOUT_STEP_SECONDS = 1;

const { t } = useI18n();
const config = computed(() => props.node.config);

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

function setCode(code: string): void {
  apply(configOp(props.node.id, ['code'], code));
}

function setTimeoutSeconds(seconds: number | null | undefined): void {
  apply(configOp(props.node.id, ['timeout_ms'], timeoutMsOf(seconds)));
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="code-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <IssueFormItem :node-id="node.id" path="/config/code" :label="t('agentNodes.fields.code')">
      <CodeField
        :model-value="config?.code ?? ''"
        :label="t('agentNodes.fields.code')"
        language="python"
        :max-length="CODE_MAX_LENGTH"
        @update:model-value="setCode"
      />
    </IssueFormItem>
    <IssueFormItem
      :node-id="node.id"
      path="/config/inputs"
      :label="t('agentNodes.fields.codeInputs')"
    >
      <CodeInputs :graph="graph" :node="node" @apply="apply" />
    </IssueFormItem>
    <IssueFormItem
      :node-id="node.id"
      path="/config/outputs"
      :label="t('agentNodes.fields.codeOutputs')"
    >
      <CodeOutputs :node="node" @apply="apply" />
    </IssueFormItem>
    <IssueFormItem
      :node-id="node.id"
      path="/config/timeout_ms"
      :label="t('agentNodes.fields.codeTimeout')"
    >
      <ElInputNumber
        :model-value="timeoutSeconds(config?.timeout_ms)"
        :min="CODE_TIMEOUT_MIN_SECONDS"
        :max="CODE_TIMEOUT_MAX_SECONDS"
        :step="TIMEOUT_STEP_SECONDS"
        :value-on-clear="CODE_TIMEOUT_DEFAULT_SECONDS"
        controls-position="right"
        :aria-label="t('agentNodes.fields.codeTimeout')"
        @change="setTimeoutSeconds"
      />
    </IssueFormItem>
  </ElForm>
</template>

<style scoped lang="scss">
.code-panel {
  :deep(.el-input-number) {
    width: 100%;
  }
}
</style>
