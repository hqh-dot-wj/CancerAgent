<script setup lang="ts">
import type { ToolCallState } from '@agent-platform/chat-ui';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { RunStepOut } from '@/api/agentRuns';
import StatusTag from '@/components/common/StatusTag.vue';
import ChildRunLink from './ChildRunLink.vue';
import DetailBlock from './DetailBlock.vue';
import FileOutputs from './FileOutputs.vue';
import { fileOutputsOf, outputsWithout, skippedFilesOf } from './runFiles';
import { formatValue, hasValue } from './runFormat';
import { useRunText } from './runText';
import StreamBlocks from './StreamBlocks.vue';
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
import { useStepDetail } from './useStepDetail';

/**
 * 步骤展开后（admin-agent-v1.md 第 5.5 节）：输入、输出的预览（格式化的 JSON）和错误；
 * 「完整内容」按 GET /runs/{id}/steps/{step_id} 取完整值，超过 64 KiB 截断的标「已截断」。
 * 智能体、工具、HTTP 请求节点另列工具调用、请求（第 17 节）：它们只在步骤详情的 detail 里，
 * 展开时就取一次，取不到不提示；还在跑的节点由调用方传事件流归并出的 liveToolCalls，不取。
 * M2.4：子流程节点的子运行（detail.child_run_id）可以点开；错误策略处理过的失败步骤（detail.error_handling）
 * 在错误旁写「已按默认值继续」「已走失败分支」，所以支持错误策略的节点失败时也取一次。
 * M3：代码节点的标准输出、标准错误（detail.code）分两块等宽显示，空的不列，截断的标「已截断」；
 * 出错时错误下面接着显示错误堆栈（traceback）。
 * M4：输出里是文件的几项列成文件，能下载；智能体、技能节点产出的文件多，预览可能被截断，取到完整输出时以它为准。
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

// 步骤还没结束：等确认的调用还可能执行
const ACTIVE_STEP: ReadonlySet<string> = new Set(['running', 'paused']);

const { t } = useI18n();
const text = useRunText();
const { detail, full, load, showFull } = useStepDetail(props);

const input = computed(() => (full.value ? full.value.input : props.step.input_preview));
const output = computed(() => (full.value ? full.value.output : props.step.output_preview));
const files = computed(() => fileOutputsOf(detail.value?.output ?? props.step.output_preview));
const skipped = computed(() => skippedFilesOf(detail.value?.detail));
const plainOutput = computed(() => outputsWithout(output.value, files.value));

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
</script>

<template>
  <div class="step-detail">
    <dl class="step-detail__blocks">
      <DetailBlock
        v-if="hasValue(input)"
        :label="t('agentRuns.steps.input')"
        :text="formatValue(input)"
        :truncated="full?.input_truncated"
      />
      <DetailBlock
        v-if="hasValue(output)"
        :label="t('agentRuns.steps.output')"
        :text="hasValue(plainOutput) ? formatValue(plainOutput) : ''"
        :truncated="full?.output_truncated"
      >
        <FileOutputs
          v-if="files.length > 0 || skipped > 0"
          :run-id="runId"
          :outputs="files"
          :skipped="skipped"
        />
      </DetailBlock>
      <DetailBlock v-if="http" :label="t('agentRuns.toolCalls.http')">
        <div class="step-detail__http">
          <code class="step-detail__url">{{ `${http.method} ${http.url}`.trim() }}</code>
          <StatusTag
            v-if="http.statusCode !== null"
            :tone="httpTone(http.statusCode)"
            :label="String(http.statusCode)"
          />
          <span v-if="http.elapsedMs !== null" class="step-detail__elapsed">
            {{ text.duration(http.elapsedMs) }}
          </span>
        </div>
      </DetailBlock>
      <DetailBlock v-if="toolCalls.length > 0" :label="t('agentRuns.toolCalls.title')">
        <ToolCallList :calls="toolCalls" />
      </DetailBlock>
      <StreamBlocks v-if="codeRun" :streams="codeRun" />
      <DetailBlock v-if="errorText || handling" :label="t('agentRuns.steps.error')">
        <template v-if="handling" #extra>
          <StatusTag tone="warning" :label="t(`agentRuns.steps.errorHandling.${handling}`)" />
        </template>
        <template v-if="errorText" #default>
          <span class="step-detail__error">{{ errorText }}</span>
        </template>
      </DetailBlock>
      <DetailBlock
        v-if="codeRun?.traceback"
        :label="t('agentRuns.steps.traceback')"
        :text="codeRun.traceback"
      />
    </dl>
    <div class="step-detail__actions">
      <ElButton
        v-if="!full && (hasValue(input) || hasValue(output))"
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
    overflow-wrap: anywhere;
  }
}
</style>
