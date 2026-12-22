<script setup lang="ts">
import { ElForm, ElFormItem, ElInputNumber, ElOption, ElSelect } from 'element-plus';
import { computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useAgentTools } from '@/views/agents/bindings/useAgentTools';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import TemplateEditor from '../../controls/TemplateEditor.vue';
import type { GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import HttpAuthField from './HttpAuthField.vue';
import HttpBodyField from './HttpBodyField.vue';
import HttpPairs from './HttpPairs.vue';
import {
  credentialIdOf,
  HTTP_METHODS,
  HTTP_TIMEOUT_DEFAULT_MS,
  HTTP_TIMEOUT_MAX_MS,
  HTTP_TIMEOUT_MIN_MS,
  HTTP_TIMEOUT_STEP_MS,
} from './httpRequest';
import { placeholderInAuthority } from './url';
import { useTargetCheck } from './useTargetCheck';

/**
 * HTTP 请求的配置面板（admin-agent-v1.md 第 4.4 节）：方法、地址（模板；协议、主机、端口里出现占位符时就地标红）、
 * 查询参数、请求头、请求体、认证、超时（1000–60000 毫秒，清空时回到 10000）。
 * 地址失焦、换凭据时查一次目标（useTargetCheck），白名单、凭据的源对不上时就地标出。
 * 每个字段改一次 emit 一个 node.config 操作，问题按 /config/… 对到字段下；disabled 时整张表单只读，也不 emit。
 */
defineOptions({ name: 'HttpRequestPanel' });

const props = defineProps<NodePanelProps<'http_request'>>();

const emit = defineEmits<NodePanelEmits>();

const QUERY = ['query'] as const;
const HEADERS = ['headers'] as const;

const { t } = useI18n();
const tools = useAgentTools();
const check = useTargetCheck(tools);

const config = computed(() => props.node.config);
const url = computed(() => config.value?.url ?? '');
const credentialId = computed(() => credentialIdOf(config.value?.auth));

const urlError = computed(() => {
  if (placeholderInAuthority(url.value)) {
    return t('agentNodes.http.urlFixed');
  }
  const code = check.urlCode(url.value, credentialId.value);
  return code ? t(`agentIssues.${code}`) : '';
});
const credentialError = computed(() => {
  const code = check.credentialCode(url.value, credentialId.value);
  return code ? t(`agentIssues.${code}`) : '';
});

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

function set(key: 'method' | 'url', value: string): void {
  apply(configOp(props.node.id, [key], value));
}

function setTimeoutMs(value: number | null | undefined): void {
  apply(configOp(props.node.id, ['timeout_ms'], value ?? HTTP_TIMEOUT_DEFAULT_MS));
}

function runCheck(): void {
  if (!props.disabled) {
    void check.run(url.value, credentialId.value);
  }
}

/** 焦点还在地址框里（如点了里面的变量按钮）不算失焦 */
function onUrlFocusOut(event: FocusEvent): void {
  const wrapper = event.currentTarget as HTMLElement | null;
  if (!wrapper?.contains(event.relatedTarget as Node | null)) {
    runCheck();
  }
}

watch(credentialId, runCheck);
</script>

<template>
  <ElForm
    :key="node.id"
    class="http-request-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <div class="http-request-panel__target">
      <IssueFormItem
        class="http-request-panel__method"
        :node-id="node.id"
        path="/config/method"
        :label="t('agentNodes.fields.method')"
      >
        <ElSelect
          :model-value="config?.method ?? 'GET'"
          :aria-label="t('agentNodes.fields.method')"
          @update:model-value="set('method', $event)"
        >
          <ElOption v-for="method in HTTP_METHODS" :key="method" :value="method" :label="method" />
        </ElSelect>
      </IssueFormItem>
      <IssueFormItem
        class="http-request-panel__url"
        :node-id="node.id"
        path="/config/url"
        :label="t('agentNodes.fields.url')"
        :local-error="urlError"
      >
        <div class="http-request-panel__url-editor" @focusout="onUrlFocusOut">
          <TemplateEditor
            :model-value="url"
            :graph="graph"
            :node-id="node.id"
            :aria-label="t('agentNodes.fields.url')"
            @update:model-value="set('url', $event)"
          />
        </div>
      </IssueFormItem>
    </div>
    <ElFormItem :label="t('agentNodes.fields.queryParams')">
      <HttpPairs
        :graph="graph"
        :node-id="node.id"
        :base="QUERY"
        :pairs="config?.query ?? []"
        @apply="apply"
      />
    </ElFormItem>
    <ElFormItem :label="t('agentNodes.fields.headers')">
      <HttpPairs
        :graph="graph"
        :node-id="node.id"
        :base="HEADERS"
        :pairs="config?.headers ?? []"
        @apply="apply"
      />
    </ElFormItem>
    <HttpBodyField :graph="graph" :node-id="node.id" :body="config?.body" @apply="apply" />
    <HttpAuthField
      :node-id="node.id"
      :auth="config?.auth"
      :local-error="credentialError"
      @apply="apply"
    />
    <IssueFormItem
      :node-id="node.id"
      path="/config/timeout_ms"
      :label="t('agentNodes.fields.httpTimeout')"
    >
      <ElInputNumber
        :model-value="config?.timeout_ms ?? HTTP_TIMEOUT_DEFAULT_MS"
        :min="HTTP_TIMEOUT_MIN_MS"
        :max="HTTP_TIMEOUT_MAX_MS"
        :step="HTTP_TIMEOUT_STEP_MS"
        :value-on-clear="HTTP_TIMEOUT_DEFAULT_MS"
        controls-position="right"
        :aria-label="t('agentNodes.fields.httpTimeout')"
        @change="setTimeoutMs"
      />
    </IssueFormItem>
  </ElForm>
</template>

<style scoped lang="scss">
.http-request-panel {
  :deep(.el-select),
  :deep(.el-input-number) {
    width: 100%;
  }

  &__target {
    display: grid;
    grid-template-columns: 112px minmax(0, 1fr);
    gap: 0 8px;
    align-items: start;
  }

  &__url-editor {
    width: 100%;
  }
}
</style>
