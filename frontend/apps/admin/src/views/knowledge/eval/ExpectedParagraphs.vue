<script setup lang="ts">
import { ElTooltip } from 'element-plus';
import { computed } from 'vue';
import type { ExpectedParagraphOut } from '@/api/knowledgeRetrieval';
import { paragraphName } from './caseForm';

/**
 * 评测集表格里一条用例的期望段落：前两个写「文档名 · 标题路径」和一行摘要，其余收成「+n」，悬停列出名字。
 * 已失效的段落不在 paragraphs 里，由失效数一列标出。
 */
const props = defineProps<{
  paragraphs: readonly ExpectedParagraphOut[];
}>();

const SHOWN = 2;

const shown = computed(() => props.paragraphs.slice(0, SHOWN));
const rest = computed(() => props.paragraphs.slice(SHOWN));
</script>

<template>
  <ul class="expected-paragraphs">
    <li v-for="item in shown" :key="item.id" class="expected-paragraphs__item">
      <span class="expected-paragraphs__name">{{ paragraphName(item) }}</span>
      <span v-if="item.snippet" class="expected-paragraphs__snippet">{{ item.snippet }}</span>
    </li>
    <li v-if="rest.length > 0">
      <ElTooltip placement="top">
        <template #content>
          <div v-for="item in rest" :key="item.id">{{ paragraphName(item) }}</div>
        </template>
        <span class="expected-paragraphs__more">+{{ rest.length }}</span>
      </ElTooltip>
    </li>
  </ul>
</template>

<style scoped lang="scss">
.expected-paragraphs {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 0;
  margin: 0;
  list-style: none;

  &__item {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }

  &__name {
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
  }

  &__snippet {
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 12px;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }

  &__more {
    font-size: 12px;
    color: var(--ap-text-secondary);
    cursor: default;
  }
}
</style>
