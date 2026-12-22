<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import { agentBrief, useAgentIo } from '@/workflow/nodes/subflow/agentIo';
import ChildRunLink from './ChildRunLink.vue';
import { formatValue, hasValue } from './runFormat';
import { useRunText } from './runText';
import { agentIdsOf, showsElapsed, TOOL_CALL_TONE, type ToolCallView } from './toolCalls';

/**
 * 步骤里的工具调用（admin-agent-v1.md 第 17 节）：每次调用一项，函数名（工具节点是操作名）、状态、耗时
 * （没有真正执行过的不写），下面是参数和结果（格式化的 JSON，后端已按预览规则截断），失败时是错误。
 * 智能体工具（M2.4）写目标智能体的名字（取不到时写函数名），旁边是函数名；有子运行时可以点开看它的步骤。
 */
const props = defineProps<{ calls: readonly ToolCallView[] }>();

const { t, te } = useI18n();
const text = useRunText();

useAgentIo(() => agentIdsOf(props.calls));

function nameOf(call: ToolCallView): string {
  const agentName = call.agentId ? agentBrief(call.agentId)?.name : undefined;
  return agentName || call.functionName || call.operation || call.agentId || call.callId;
}

/** 名字旁边的代码：智能体工具是函数名，智能体节点调的工具是操作名 */
function codeOf(call: ToolCallView): string {
  const code = call.agentId ? call.functionName : call.functionName && call.operation;
  return code && code !== nameOf(call) ? code : '';
}

function statusText(status: string): string {
  const key = `agentRuns.toolCalls.status.${status}`;
  return te(key) ? t(key) : status;
}

// 错误码的文案后面接上工具给的原因
function errorText(call: ToolCallView): string {
  const codeText = text.errorText(call.error);
  const message = call.error?.message ?? '';
  return message && message !== codeText
    ? t('agentRuns.steps.errorWithMessage', { text: codeText, message })
    : codeText;
}
</script>

<template>
  <ul class="tool-call-list">
    <li v-for="call in calls" :key="call.callId" class="tool-call-list__item">
      <div class="tool-call-list__head">
        <span class="tool-call-list__name">{{ nameOf(call) }}</span>
        <code v-if="codeOf(call)" class="tool-call-list__operation">{{ codeOf(call) }}</code>
        <StatusTag
          v-if="call.status"
          :tone="TOOL_CALL_TONE[call.status] ?? 'info'"
          :label="statusText(call.status)"
        />
        <span v-if="showsElapsed(call)" class="tool-call-list__elapsed">
          {{ text.duration(call.elapsedMs) }}
        </span>
        <ChildRunLink v-if="call.childRunId" :run-id="call.childRunId" />
      </div>
      <dl class="tool-call-list__blocks">
        <div v-if="hasValue(call.arguments)" class="tool-call-list__block">
          <dt>{{ t('agentRuns.toolCalls.arguments') }}</dt>
          <dd>
            <pre class="tool-call-list__pre">{{ formatValue(call.arguments) }}</pre>
          </dd>
        </div>
        <div v-if="hasValue(call.result)" class="tool-call-list__block">
          <dt>{{ t('agentRuns.toolCalls.result') }}</dt>
          <dd>
            <pre class="tool-call-list__pre">{{ formatValue(call.result) }}</pre>
          </dd>
        </div>
        <div v-if="call.error" class="tool-call-list__block">
          <dt>{{ t('agentRuns.steps.error') }}</dt>
          <dd class="tool-call-list__error">{{ errorText(call) }}</dd>
        </div>
      </dl>
    </li>
  </ul>
</template>

<style scoped lang="scss">
.tool-call-list {
  display: grid;
  gap: 8px;
  padding: 0;
  margin: 0;
  list-style: none;

  &__item {
    display: grid;
    gap: 6px;
    min-width: 0;
    padding: 8px;
    border: 1px solid var(--ap-border-color);
    border-radius: 4px;
  }

  &__head {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 8px;
    align-items: center;
    min-width: 0;
  }

  &__name {
    font-size: 13px;
    font-weight: 600;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
  }

  &__operation,
  &__pre {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }

  &__operation,
  &__elapsed {
    color: var(--ap-text-secondary);
  }

  &__elapsed {
    font-size: 12px;
  }

  &__blocks {
    display: grid;
    gap: 6px;
    margin: 0;

    dt {
      font-size: 12px;
      color: var(--ap-text-secondary);
    }

    dd {
      min-width: 0;
      margin: 0;
    }
  }

  &__block {
    display: grid;
    gap: 2px;
  }

  &__pre {
    max-height: 240px;
    padding: 6px 8px;
    margin: 0;
    overflow: auto;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    background: var(--ap-bg-page);
    border-radius: 4px;
  }

  &__error {
    font-size: 13px;
    color: var(--el-color-danger);
  }
}
</style>
