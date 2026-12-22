<script setup lang="ts">
import { ElForm, ElInputNumber, ElRadio, ElRadioGroup, ElSwitch } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ConfigPath, GraphOp } from '../dsl/graph';
import { nodeOutputs } from '../dsl/nodeIo';
import type { AnyNode, ErrorPolicy, Graph, JsonValue } from '../dsl/types';
import type { RequiredIntBound } from './bounds';
import ErrorDefaultRow from './ErrorDefaultRow.vue';
import {
  CLASS_ID_OUTPUT,
  defaultFields,
  errorPolicyOp,
  initialDefaults,
  ON_ERROR_MODES,
  type OnError,
  RETRY_INTERVAL,
  RETRY_TIMES,
  samePolicy,
  withOnError,
  withRetry,
} from './errorPolicy';
import FieldGroup from './FieldGroup.vue';
import IssueFormItem from './IssueFormItem.vue';

/**
 * 「出错时」一组（admin-agent-v1.md 第 4.10 节）：支持错误策略的节点在配置面板末尾多出这一组，
 * 由 Inspector 放在节点面板后面。字段对应 error_policy：
 * - 重试：开关，打开后是次数（1–3）和间隔（100–5000 毫秒）；
 * - 失败时：终止运行（默认，不写 error_policy）、输出默认值、走失败分支（卡片上多一个 error 出口）；
 * - 默认值：按节点的输出逐项给常量（ErrorDefaultRow）。
 * 开关、换方式是一次替换整份 error_policy 的操作；从「走失败分支」换走时，error 出口连出的线在同一个操作里
 * 删掉（node.errorPolicy，撤销时一起回来）。改次数、间隔、某一项默认值只改那一格。disabled 时只读，不 emit。
 */
defineOptions({ name: 'ErrorPolicyFields' });

const props = defineProps<{
  graph: Graph;
  node: AnyNode;
  disabled: boolean;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

type RetryKey = 'max_retries' | 'interval_ms';

const { t } = useI18n();
const policy = computed<ErrorPolicy | null>(() => props.node.error_policy ?? null);
const retry = computed(() => policy.value?.retry ?? null);
const onError = computed<OnError>(() => policy.value?.on_error ?? 'terminate');
const defaults = computed(() => policy.value?.default_output ?? {});
const fields = computed(() =>
  defaultFields(nodeOutputs(props.node, props.graph.kind), policy.value?.default_output),
);
const classes = computed(() =>
  props.node.type === 'question_classifier' ? (props.node.config?.classes ?? []) : null,
);

function apply(path: ConfigPath, value: unknown): void {
  if (!props.disabled) {
    emit('apply', errorPolicyOp(props.node.id, path, value));
  }
}

function replace(next: ErrorPolicy | null): void {
  if (!samePolicy(next, policy.value)) {
    apply([], next);
  }
}

function setRetry(enabled: unknown): void {
  replace(withRetry(policy.value, enabled === true));
}

function setOnError(value: unknown): void {
  const mode = ON_ERROR_MODES.find((item) => item === value);
  if (mode) {
    replace(withOnError(policy.value, mode, initialDefaults(props.node)));
  }
}

function setRetryValue(key: RetryKey, bound: RequiredIntBound, value: number | undefined): void {
  apply(['retry', key], value ?? bound.fallback);
}

function setDefault(name: string, value: JsonValue | undefined): void {
  apply(['default_output', name], value);
}

function classesOf(name: string) {
  return name === CLASS_ID_OUTPUT ? classes.value : null;
}
</script>

<template>
  <ElForm class="error-policy-fields" label-position="top" :disabled="disabled" @submit.prevent>
    <FieldGroup :title="t('agentNodes.groups.onError')">
      <IssueFormItem
        :node-id="node.id"
        path="/error_policy/retry"
        :label="t('agentNodes.fields.retry')"
      >
        <ElSwitch
          :model-value="retry !== null"
          :aria-label="t('agentNodes.fields.retry')"
          @update:model-value="setRetry"
        />
      </IssueFormItem>
      <div v-if="retry" class="error-policy-fields__retry">
        <IssueFormItem
          :node-id="node.id"
          path="/error_policy/retry/max_retries"
          :label="t('agentNodes.fields.maxRetries')"
        >
          <ElInputNumber
            :model-value="retry.max_retries"
            :min="RETRY_TIMES.min"
            :max="RETRY_TIMES.max"
            :step="RETRY_TIMES.step"
            :precision="0"
            :value-on-clear="RETRY_TIMES.fallback"
            controls-position="right"
            :aria-label="t('agentNodes.fields.maxRetries')"
            @change="setRetryValue('max_retries', RETRY_TIMES, $event)"
          />
        </IssueFormItem>
        <IssueFormItem
          :node-id="node.id"
          path="/error_policy/retry/interval_ms"
          :label="t('agentNodes.fields.retryInterval')"
        >
          <ElInputNumber
            :model-value="retry.interval_ms"
            :min="RETRY_INTERVAL.min"
            :max="RETRY_INTERVAL.max"
            :step="RETRY_INTERVAL.step"
            :precision="0"
            :value-on-clear="RETRY_INTERVAL.fallback"
            controls-position="right"
            :aria-label="t('agentNodes.fields.retryInterval')"
            @change="setRetryValue('interval_ms', RETRY_INTERVAL, $event)"
          />
        </IssueFormItem>
      </div>
      <IssueFormItem
        :node-id="node.id"
        path="/error_policy/on_error"
        :label="t('agentNodes.fields.onError')"
      >
        <ElRadioGroup
          :model-value="onError"
          :aria-label="t('agentNodes.fields.onError')"
          @update:model-value="setOnError"
        >
          <ElRadio v-for="mode in ON_ERROR_MODES" :key="mode" :value="mode">
            {{ t(`agentNodes.errorPolicy.modes.${mode}`) }}
          </ElRadio>
        </ElRadioGroup>
      </IssueFormItem>
      <IssueFormItem
        v-if="onError === 'default'"
        :node-id="node.id"
        path="/error_policy/default_output"
        :label="t('agentNodes.fields.defaultOutput')"
      >
        <div class="error-policy-fields__defaults">
          <ErrorDefaultRow
            v-for="field in fields"
            :key="field.name"
            :node-id="node.id"
            :field="field"
            :value="defaults[field.name]"
            :classes="classesOf(field.name)"
            @update="setDefault(field.name, $event)"
          />
        </div>
      </IssueFormItem>
    </FieldGroup>
  </ElForm>
</template>

<style scoped lang="scss">
.error-policy-fields {
  &__retry {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0 12px;

    :deep(.el-input-number) {
      width: 100%;
    }
  }

  &__defaults {
    width: 100%;
    padding: 8px 12px 0;
    background: var(--el-fill-color-lighter);
    border-radius: var(--el-border-radius-base);

    // 嵌在「默认值」这一项里的各项：Element Plus 把嵌套的 form-item 间距清零，错误提示要留出位置
    :deep(.el-form-item) {
      margin-bottom: 18px;
    }
  }
}
</style>
