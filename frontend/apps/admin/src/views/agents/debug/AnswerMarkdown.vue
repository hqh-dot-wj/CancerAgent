<script setup lang="ts">
import { MarkdownContent } from '@agent-platform/chat-ui';
import { onBeforeUnmount, ref, watch } from 'vue';

/**
 * 回答的 Markdown（admin-agent-v1.md 第 5.3 节）：模型输出按不可信内容处理，MarkdownContent 直接渲染成
 * VNode，文字都是文本节点，不写 HTML 字符串。流式输出时按帧节流：一帧里来再多 delta 也只重渲染一次。
 */
const props = defineProps<{ text: string }>();

const shown = ref(props.text);
// 0 表示没有排队的帧
let frame = 0;

function paint(): void {
  frame = 0;
  shown.value = props.text;
}

watch(
  () => props.text,
  () => {
    if (frame === 0) {
      frame = requestAnimationFrame(paint);
    }
  },
);
onBeforeUnmount(() => {
  if (frame !== 0) {
    cancelAnimationFrame(frame);
  }
});
</script>

<template>
  <MarkdownContent class="answer-markdown" :text="shown" />
</template>

<style scoped lang="scss">
.answer-markdown {
  font-size: 14px;
  line-height: 1.7;
  color: var(--ap-text-primary);
  overflow-wrap: anywhere;

  :deep(p),
  :deep(ul),
  :deep(ol),
  :deep(pre),
  :deep(blockquote),
  :deep(table) {
    margin: 0 0 8px;
  }

  :deep(> :last-child) {
    margin-bottom: 0;
  }

  :deep(ul),
  :deep(ol) {
    padding-left: 20px;
  }

  :deep(pre) {
    padding: 8px 10px;
    overflow: auto;
    font-size: 12px;
    background: var(--ap-bg-page);
    border-radius: 4px;
  }

  :deep(code) {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  :deep(blockquote) {
    padding-left: 10px;
    color: var(--ap-text-secondary);
    border-left: 3px solid var(--ap-border-color);
  }

  :deep(table) {
    border-collapse: collapse;
  }

  :deep(th),
  :deep(td) {
    padding: 4px 8px;
    border: 1px solid var(--ap-border-color);
  }
}
</style>
