<script setup lang="ts">
import type { RunState } from '@agent-platform/chat-ui';
import { computed } from 'vue';
import RunSummary from './RunSummary.vue';
import { formatValue, isStructured } from './runFormat';

/**
 * 任务型的结果（admin-agent-v1.md 第 5.4 节）：run.end 的 outputs 逐项列出，字符串保留换行，
 * 对象和数组按格式化的 JSON；末尾是状态和读数。
 */
const props = withDefaults(
  defineProps<{
    state: RunState;
    canRetry?: boolean;
    failure?: string;
    startedAt?: string | null;
  }>(),
  { canRetry: false, failure: '', startedAt: null },
);

const emit = defineEmits<{
  retry: [];
  reconnect: [];
  detail: [];
}>();

const outputs = computed(() =>
  Object.entries(props.state.outputs ?? {}).map(([name, value]) => ({
    name,
    text: formatValue(value),
    structured: isStructured(value),
  })),
);
</script>

<template>
  <div class="task-result">
    <dl v-if="outputs.length > 0" class="task-result__outputs">
      <div v-for="item in outputs" :key="item.name" class="task-result__output">
        <dt class="task-result__name">{{ item.name }}</dt>
        <!-- 保留换行：v-text 不会在前后多出模板里的空白 -->
        <dd
          class="task-result__value"
          :class="{ 'is-structured': item.structured }"
          v-text="item.text"
        />
      </div>
    </dl>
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
</template>

<style scoped lang="scss">
.task-result {
  display: flex;
  flex-direction: column;
  gap: 12px;

  &__outputs {
    display: grid;
    gap: 12px;
    margin: 0;
  }

  &__output {
    display: grid;
    gap: 4px;
  }

  &__name {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__value {
    margin: 0;
    font-size: 14px;
    line-height: 1.6;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
    white-space: pre-wrap;

    &.is-structured {
      max-height: 320px;
      padding: 8px 10px;
      overflow: auto;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
      background: var(--ap-bg-page);
      border-radius: 4px;
    }
  }
}
</style>
