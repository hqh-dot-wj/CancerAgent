<script setup lang="ts">
import type { ToolCallState } from '@agent-platform/chat-ui';
import { ElButton } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { getRunStep, type RunStepDetailOut, type RunStepOut } from '@/api/agentRuns';
import { showProblem } from '@/api/problem';
import StatusTag from '@/components/common/StatusTag.vue';
import { type LatestLoad, useLatestLoad } from '@/composables/useLatestLoad';
import { ERROR_POLICY_TYPES } from '@/workflow/dsl/nodeIo';
import type { NodeType } from '@/workflow/dsl/types';
import ChildRunLink from './ChildRunLink.vue';
import { formatValue, hasValue } from './runFormat';
import { useRunText } from './runText';
import ToolCallList from './ToolCallList.vue';
import {
  childRunOf,
  codeRunOf,
  errorHandlingOf,
  httpCallOf,
  httpTone,
  liveCallViews,
  toolCallsOf,
} from './toolCalls';

/**
 * 步骤展开后（admin-agent-v1.md 第 5.5 节）：输入、输出的预览（格式化的 JSON）和错误；
 * 「完整内容」按 GET /runs/{id}/steps/{step_id} 取完整值，超过 64 KiB 截断的标「已截断」。
 * 智能体、工具、HTTP 请求节点另列工具调用、请求（第 17 节）：它们只在步骤详情的 detail 里，
 * 展开时就取一次，取不到不提示；还在跑的节点由调用方传事件流归并出的 liveToolCalls，不取。
 * M2.4：子流程节点的子运行（detail.child_run_id）可以点开；错误策略处理过的失败步骤（detail.error_handling）
 * 在错误旁写「已按默认值继续」「已走失败分支」，所以支持错误策略的节点失败时也取一次。
 * M3：代码节点的标准输出、标准错误（detail.code）分两块等宽显示，空的不列，截断的标「已截断」；
 * 出错时错误下面接着显示错误堆栈（traceback）。
 */
const props = withDefaults(
  defineProps<{
    runId: string;
    step: RunStepOut;
    /** 还在跑的节点：事件流归并出的工具调用（chat-ui 的 NodeRunState.toolCalls） */
    liveToolCalls?: readonly ToolCallState[] | null;
    /** 运行已经结束：步骤还停着（等确认）时，等确认的调用也按未执行显示 */
    runEnded?: boolean;
  }>(),
  { liveToolCalls: null, runEnded: false },
);

// detail 里有工具调用、请求、子运行、代码输出的节点
const DETAIL_TYPES: ReadonlySet<string> = new Set([
  'agent',
  'tool',
  'http_request',
  'subflow',
  'code',
]);
// 步骤还没结束：等确认的调用还可能执行
const ACTIVE_STEP: ReadonlySet<string> = new Set(['running', 'paused']);

const { t } = useI18n();
const text = useRunText();
const detail = shallowRef<RunStepDetailOut | null>(null);
// 点过「完整内容」：输入、输出换成 detail 里的完整值
const expanded = ref(false);
const load = useLatestLoad({ onError: showProblem });
const quiet = useLatestLoad();
const full = computed(() => (expanded.value ? detail.value : null));

const blocks = computed(() => {
  const shown = full.value;
  return [
    {
      key: 'input',
      label: t('agentRuns.steps.input'),
      value: shown ? shown.input : props.step.input_preview,
      truncated: shown?.input_truncated === true,
    },
    {
      key: 'output',
      label: t('agentRuns.steps.output'),
      value: shown ? shown.output : props.step.output_preview,
      truncated: shown?.output_truncated === true,
    },
  ].filter((block) => hasValue(block.value));
});

const settled = computed(() => props.runEnded || !ACTIVE_STEP.has(props.step.status));
const toolCalls = computed(() =>
  props.liveToolCalls
    ? liveCallViews(props.liveToolCalls)
    : toolCallsOf(detail.value?.detail, settled.value),
);
const http = computed(() => httpCallOf(detail.value?.detail));
const childRunId = computed(() => childRunOf(detail.value?.detail));
const handling = computed(() => errorHandlingOf(detail.value?.detail));
const codeRun = computed(() => codeRunOf(detail.value?.detail));
const codeBlocks = computed(() => {
  const run = codeRun.value;
  if (!run) {
    return [];
  }
  return [
    {
      key: 'stdout',
      label: t('agentRuns.steps.stdout'),
      text: run.stdout,
      truncated: run.stdoutTruncated,
    },
    {
      key: 'stderr',
      label: t('agentRuns.steps.stderr'),
      text: run.stderr,
      truncated: run.stderrTruncated,
    },
  ].filter((block) => block.text !== '');
});

// 错误码的文案后面接上后端的 message（模型、工具给的原因）
const errorText = computed(() => {
  const error = props.step.error;
  if (!error) {
    return '';
  }
  const codeText = text.errorText(error);
  return error.message && error.message !== codeText
    ? t('agentRuns.steps.errorWithMessage', { text: codeText, message: error.message })
    : codeText;
});

/** 不点「完整内容」也要取 detail：有工具调用、请求、子运行的节点，或者失败了、可能按错误策略处理过 */
function wantsDetail(step: RunStepOut): boolean {
  const type = step.node_type;
  return (
    DETAIL_TYPES.has(type) || (step.status === 'failed' && ERROR_POLICY_TYPES.has(type as NodeType))
  );
}

function fetchDetail(loader: LatestLoad): void {
  void loader.run(
    (signal) => getRunStep(props.runId, props.step.id, signal),
    (result) => {
      detail.value = result;
    },
  );
}

// 换了步骤、步骤的状态变了（跑完了）时重取；点过「完整内容」的接着显示完整值
watch(
  () => [props.runId, props.step.id, props.step.status, props.liveToolCalls === null] as const,
  () => {
    detail.value = null;
    if (expanded.value) {
      fetchDetail(load);
    } else if (props.liveToolCalls === null && wantsDetail(props.step)) {
      fetchDetail(quiet);
    }
  },
  { immediate: true },
);

function showFull(): void {
  expanded.value = true;
  if (!detail.value) {
    fetchDetail(load);
  }
}
</script>

<template>
  <div class="step-detail">
    <dl class="step-detail__blocks">
      <div v-for="block in blocks" :key="block.key" class="step-detail__block">
        <dt class="step-detail__label">
          {{ block.label }}
          <StatusTag
            v-if="block.truncated"
            tone="warning"
            :label="t('agentRuns.steps.truncated')"
          />
        </dt>
        <dd class="step-detail__value">
          <pre class="step-detail__pre">{{ formatValue(block.value) }}</pre>
        </dd>
      </div>
      <div v-if="http" class="step-detail__block">
        <dt class="step-detail__label">{{ t('agentRuns.toolCalls.http') }}</dt>
        <dd class="step-detail__value step-detail__http">
          <code class="step-detail__url">{{ `${http.method} ${http.url}`.trim() }}</code>
          <StatusTag
            v-if="http.statusCode !== null"
            :tone="httpTone(http.statusCode)"
            :label="String(http.statusCode)"
          />
          <span v-if="http.elapsedMs !== null" class="step-detail__elapsed">
            {{ text.duration(http.elapsedMs) }}
          </span>
        </dd>
      </div>
      <div v-if="toolCalls.length > 0" class="step-detail__block">
        <dt class="step-detail__label">{{ t('agentRuns.toolCalls.title') }}</dt>
        <dd class="step-detail__value"><ToolCallList :calls="toolCalls" /></dd>
      </div>
      <div v-for="block in codeBlocks" :key="block.key" class="step-detail__block">
        <dt class="step-detail__label">
          {{ block.label }}
          <StatusTag
            v-if="block.truncated"
            tone="warning"
            :label="t('agentRuns.steps.truncated')"
          />
        </dt>
        <dd class="step-detail__value">
          <pre class="step-detail__pre">{{ block.text }}</pre>
        </dd>
      </div>
      <div v-if="errorText || handling" class="step-detail__block">
        <dt class="step-detail__label">
          {{ t('agentRuns.steps.error') }}
          <StatusTag
            v-if="handling"
            tone="warning"
            :label="t(`agentRuns.steps.errorHandling.${handling}`)"
          />
        </dt>
        <dd v-if="errorText" class="step-detail__value step-detail__error">{{ errorText }}</dd>
      </div>
      <div v-if="codeRun?.traceback" class="step-detail__block">
        <dt class="step-detail__label">{{ t('agentRuns.steps.traceback') }}</dt>
        <dd class="step-detail__value">
          <pre class="step-detail__pre">{{ codeRun.traceback }}</pre>
        </dd>
      </div>
    </dl>
    <div class="step-detail__actions">
      <ElButton
        v-if="!full && blocks.length > 0"
        link
        type="primary"
        :loading="load.loading"
        @click="showFull"
      >
        {{ t('agentRuns.steps.full') }}
      </ElButton>
      <ChildRunLink v-if="childRunId" :run-id="childRunId" />
    </div>
  </div>
</template>

<style scoped lang="scss">
.step-detail {
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;

  &__blocks {
    display: grid;
    gap: 8px;
    width: 100%;
    margin: 0;
  }

  &__actions {
    display: flex;
    gap: 12px;
    align-items: center;

    &:empty {
      display: none;
    }
  }

  &__block {
    display: grid;
    gap: 4px;
  }

  &__label {
    display: flex;
    gap: 6px;
    align-items: center;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__value {
    min-width: 0;
    margin: 0;
  }

  &__pre {
    max-height: 320px;
    padding: 6px 8px;
    margin: 0;
    overflow: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    background: var(--ap-bg-page);
    border-radius: 4px;
  }

  &__http {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 8px;
    align-items: center;
  }

  &__url {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
  }

  &__elapsed {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__error {
    font-size: 13px;
    color: var(--el-color-danger);
  }
}
</style>
