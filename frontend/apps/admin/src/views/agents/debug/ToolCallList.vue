<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import { agentBrief, useAgentIo } from '@/workflow/nodes/subflow/agentIo';
import ChildRunLink from './ChildRunLink.vue';
import DetailBlock from './DetailBlock.vue';
import { formatValue, hasValue } from './runFormat';
import { useRunText } from './runText';
import ScriptRunBlocks from './ScriptRunBlocks.vue';
import { resultShown, unshownArguments } from './skillCalls';
import { agentIdsOf, showsElapsed, TOOL_CALL_TONE, type ToolCallView } from './toolCalls';

/**
 * 步骤里的工具调用（admin-agent-v1.md 第 17 节）：每次调用一项，函数名（工具节点是操作名）、状态、耗时
 * （没有真正执行过的不写），下面是参数和结果（格式化的 JSON，后端已按预览规则截断），失败时是错误。
 * 智能体工具（M2.4）写目标智能体的名字（取不到时写函数名），旁边是函数名；有子运行时可以点开看它的步骤。
 * 技能的调用（store-v1.md 12.4）写技能名，旁边是「激活」「读取」加路径、「运行」加脚本名；脚本的参数和结果
 * 分栏列出，读到的说明、文件可能很长，先收起。
 */
const props = defineProps<{ calls: readonly ToolCallView[] }>();

const { t, te } = useI18n();
const text = useRunText();

useAgentIo(() => agentIdsOf(props.calls));

function nameOf(call: ToolCallView): string {
  const agentName = call.agentId ? agentBrief(call.agentId)?.name : undefined;
  const shown = agentName || call.skill?.name;
  return shown || call.functionName || call.operation || call.agentId || call.callId;
}

/** 名字旁边的代码：技能的是路径或脚本名，智能体工具是函数名，智能体节点调的工具是操作名 */
function codeOf(call: ToolCallView): string {
  if (call.skill) {
    return call.skill.path ?? call.skill.script ?? '';
  }
  const code = call.agentId ? call.functionName : call.functionName && call.operation;
  return code && code !== nameOf(call) ? code : '';
}

function statusText(status: string): string {
  const key = `agentRuns.toolCalls.status.${status}`;
  return te(key) ? t(key) : status;
}

function argumentsOf(call: ToolCallView): unknown {
  return call.skill ? unshownArguments(call.skill, call.arguments) : call.arguments;
}

function hasResult(call: ToolCallView): boolean {
  return hasValue(call.result) && !(call.skill && resultShown(call.skill));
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
        <span v-if="call.skill" class="tool-call-list__action">
          {{ t(`agentRuns.toolCalls.skill.${call.skill.action}`) }}
        </span>
        <code v-if="codeOf(call)" class="tool-call-list__operation">{{ codeOf(call) }}</code>
        <StatusTag
          v-if="call.status"
          :tone="TOOL_CALL_TONE[call.status] ?? 'info'"
          :label="statusText(call.status)"
        />
        <StatusTag
          v-if="typeof call.skill?.exitCode === 'number'"
          :tone="call.skill.exitCode === 0 ? 'info' : 'danger'"
          :label="t('agentRuns.scripts.exitCode', { n: call.skill.exitCode })"
        />
        <span v-if="showsElapsed(call)" class="tool-call-list__elapsed">
          {{ text.duration(call.elapsedMs) }}
        </span>
        <ChildRunLink v-if="call.childRunId" :run-id="call.childRunId" />
      </div>
      <dl class="tool-call-list__blocks">
        <DetailBlock
          v-if="hasValue(argumentsOf(call))"
          :label="t('agentRuns.toolCalls.arguments')"
          :text="formatValue(argumentsOf(call))"
        />
        <ScriptRunBlocks v-if="call.skill?.action === 'run'" :run="call.skill" />
        <DetailBlock
          v-if="hasResult(call)"
          :label="t('agentRuns.toolCalls.result')"
          :text="formatValue(call.result)"
          :foldable="call.skill !== null && call.skill.action !== 'run'"
        />
        <DetailBlock v-if="call.error" :label="t('agentRuns.steps.error')">
          <span class="tool-call-list__error">{{ errorText(call) }}</span>
        </DetailBlock>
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

  &__operation {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    overflow-wrap: anywhere;
  }

  &__action,
  &__operation,
  &__elapsed {
    color: var(--ap-text-secondary);
  }

  &__action,
  &__elapsed {
    font-size: 12px;
  }

  &__blocks {
    display: grid;
    gap: 6px;
    margin: 0;

    &:empty {
      display: none;
    }
  }

  &__error {
    font-size: 13px;
    color: var(--el-color-danger);
  }
}
</style>
