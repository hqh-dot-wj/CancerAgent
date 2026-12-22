<script setup lang="ts">
import type { RunUsage } from '@agent-platform/chat-ui';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRunText } from './runText';

/**
 * 运行的读数，只写指标名和数值（admin-agent-v1.md 第 9 节）：
 * 「耗时 3.2 秒」「输入 1,024 tokens」「输出 256 tokens」「花费 0.012 元」。没有的项不显示。
 */
const props = withDefaults(
  defineProps<{
    elapsedMs?: number | null;
    /** run.end 的 usage 或运行接口的 usage */
    usage?: Pick<RunUsage, 'input_tokens' | 'output_tokens' | 'cost_cny'> | null;
  }>(),
  { elapsedMs: null, usage: null },
);

const { t } = useI18n();
const text = useRunText();

const items = computed(() => {
  const list: { key: string; text: string }[] = [];
  if (typeof props.elapsedMs === 'number') {
    list.push({
      key: 'elapsed',
      text: t('agentRuns.readouts.elapsed', { value: text.duration(props.elapsedMs) }),
    });
  }
  const usage = props.usage;
  if (usage) {
    list.push(
      {
        key: 'input',
        text: t('agentRuns.readouts.inputTokens', { n: text.count(usage.input_tokens) }),
      },
      {
        key: 'output',
        text: t('agentRuns.readouts.outputTokens', { n: text.count(usage.output_tokens) }),
      },
      { key: 'cost', text: t('agentRuns.readouts.cost', { n: text.cost(usage.cost_cny) }) },
    );
  }
  return list;
});
</script>

<template>
  <span v-if="items.length > 0" class="run-readouts">
    <span v-for="item in items" :key="item.key" class="run-readouts__item">{{ item.text }}</span>
  </span>
</template>

<style scoped lang="scss">
.run-readouts {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--ap-text-secondary);
}
</style>
