<script setup lang="ts">
import type { AnswerSegment, RunState } from '@agent-platform/chat-ui';
import { computed } from 'vue';
import AnswerMarkdown from './AnswerMarkdown.vue';
import CitationList from './CitationList.vue';
import RunSummary from './RunSummary.vue';

/**
 * 对话的一轮（admin-agent-v1.md 第 5.4 节）：用户的问题、助手的回答（各回复节点一段）、默认收起的引用，
 * 末尾是状态、读数和「详情」。从画布发起的单节点试跑、从这里运行没有问题，换成方式（note）。
 */
const props = withDefaults(
  defineProps<{
    query: string;
    /** 运行的方式：「单节点「大模型」」「从「大模型」开始」；完整运行为空 */
    note?: string;
    state: RunState;
    canRetry?: boolean;
    failure?: string;
    startedAt?: string | null;
  }>(),
  { note: '', canRetry: false, failure: '', startedAt: null },
);

const emit = defineEmits<{
  retry: [];
  reconnect: [];
  detail: [];
}>();

// 流已过期时只收到合成的 run.end，没有分段，显示它带的 answer
const segments = computed<readonly AnswerSegment[]>(() => {
  if (props.state.segments.length > 0) {
    return props.state.segments;
  }
  return props.state.answer ? [{ nodeId: '', text: props.state.answer }] : [];
});
</script>

<template>
  <div class="chat-turn">
    <div v-if="query" class="chat-turn__query">{{ query }}</div>
    <div v-if="note" class="chat-turn__note">{{ note }}</div>
    <div class="chat-turn__answer">
      <AnswerMarkdown v-for="segment in segments" :key="segment.nodeId" :text="segment.text" />
      <CitationList v-if="state.citations.length > 0" :citations="state.citations" />
      <RunSummary
        :state="state"
        :can-retry="canRetry"
        :failure="failure"
        :started-at="startedAt"
        @retry="emit('retry')"
        @reconnect="emit('reconnect')"
        @detail="emit('detail')"
      />
    </div>
  </div>
</template>

<style scoped lang="scss">
.chat-turn {
  display: flex;
  flex-direction: column;
  gap: 8px;

  &__query {
    align-self: flex-end;
    max-width: 85%;
    padding: 8px 12px;
    font-size: 14px;
    line-height: 1.6;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    background: var(--el-color-primary-light-9);
    border-radius: 8px;
  }

  &__note {
    align-self: flex-end;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__answer {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
}
</style>
