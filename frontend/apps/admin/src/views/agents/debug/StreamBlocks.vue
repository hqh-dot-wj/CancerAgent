<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import DetailBlock from './DetailBlock.vue';
import type { OutputStreams } from './skillCalls';

/** 代码节点、技能的脚本跑完后的标准输出、标准错误：空的不列，截断过的标「已截断」 */
const props = defineProps<{ streams: OutputStreams }>();

const { t } = useI18n();
const blocks = computed(() =>
  [
    {
      key: 'stdout',
      label: t('agentRuns.steps.stdout'),
      text: props.streams.stdout,
      truncated: props.streams.stdoutTruncated,
    },
    {
      key: 'stderr',
      label: t('agentRuns.steps.stderr'),
      text: props.streams.stderr,
      truncated: props.streams.stderrTruncated,
    },
  ].filter((block) => block.text !== ''),
);
</script>

<template>
  <DetailBlock
    v-for="block in blocks"
    :key="block.key"
    :label="block.label"
    :text="block.text"
    :truncated="block.truncated"
  />
</template>
