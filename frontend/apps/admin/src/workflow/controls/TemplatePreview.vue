<script setup lang="ts">
import { computed } from 'vue';
import { parseTemplate } from '../dsl/template';
import { useCardGraph } from './cardGraph';
import { useNodeNames } from './labels';

/**
 * 卡片上的模板摘要（模板、回复节点，admin-agent-v1.md 第 4.4 节）：正文的第一个非空行，超长省略；
 * 占位符显示成「节点名 / 输出名」的标签，悬停显示原文。节点名按 useCardGraph 的图取。空模板不渲染。
 */
defineOptions({ name: 'TemplatePreview' });

const props = defineProps<{ text: string }>();

interface Part {
  key: number;
  text: string;
  /** 占位符的原文；文字段为空串 */
  raw: string;
}

const graph = useCardGraph();
const names = useNodeNames();

const firstLine = computed(
  () => props.text.split(/\r\n|\r|\n/).find((line) => line.trim() !== '') ?? '',
);

const parts = computed<Part[]>(() =>
  parseTemplate(firstLine.value).map((segment) =>
    segment.kind === 'text'
      ? { key: segment.from, text: segment.text, raw: '' }
      : {
          key: segment.from,
          text: `${names.sourceName(graph.value, segment.namespace)} / ${segment.name}`,
          raw: segment.raw,
        },
  ),
);
</script>

<template>
  <p v-if="parts.length > 0" class="template-preview">
    <template v-for="part in parts" :key="part.key">
      <span v-if="part.raw" class="template-preview__chip" :title="part.raw">{{ part.text }}</span>
      <template v-else>{{ part.text }}</template>
    </template>
  </p>
</template>

<style scoped lang="scss">
.template-preview {
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  font-size: 12px;
  line-height: 20px;
  color: var(--el-text-color-regular);
  white-space: nowrap;

  &__chip {
    padding: 0 4px;
    margin: 0 1px;
    color: var(--el-color-primary);
    background: var(--el-color-primary-light-9);
    border-radius: 4px;
  }
}
</style>
