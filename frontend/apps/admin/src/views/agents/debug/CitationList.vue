<script setup lang="ts">
import type { Citation } from '@agent-platform/chat-ui';
import { ArrowDown, ArrowUp } from '@element-plus/icons-vue';
import { ElButton, ElIcon } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';

/** 回答下的引用（admin-agent-v1.md 第 5.4 节）：默认收起，展开后每条是文档名、标题路径、页码、分数 */
defineProps<{ citations: readonly Citation[] }>();

const SCORE_DIGITS = 3;

const { t } = useI18n();
const open = ref(false);

function titlePath(citation: Citation): string {
  return (citation.title_path ?? []).join(t('agentRuns.citations.pathSeparator'));
}

function pages(citation: Citation): string {
  const { page_start: start, page_end: end } = citation;
  if (typeof start !== 'number') {
    return '';
  }
  return typeof end === 'number' && end !== start
    ? t('agentRuns.citations.pages', { start, end })
    : t('agentRuns.citations.page', { n: start });
}

function score(citation: Citation): string {
  return typeof citation.score === 'number'
    ? t('agentRuns.citations.score', { n: citation.score.toFixed(SCORE_DIGITS) })
    : '';
}
</script>

<template>
  <div class="citation-list">
    <ElButton link size="small" :aria-expanded="open" @click="open = !open">
      {{ t('agentRuns.citations.toggle', { n: citations.length }) }}
      <ElIcon class="el-icon--right">
        <ArrowUp v-if="open" />
        <ArrowDown v-else />
      </ElIcon>
    </ElButton>
    <ol v-if="open" class="citation-list__items">
      <li v-for="citation in citations" :key="citation.paragraph_id" class="citation-list__item">
        <span class="citation-list__name">{{ citation.document_name }}</span>
        <span v-if="titlePath(citation)" class="citation-list__meta">{{
          titlePath(citation)
        }}</span>
        <span v-if="pages(citation)" class="citation-list__meta">{{ pages(citation) }}</span>
        <span v-if="score(citation)" class="citation-list__meta">{{ score(citation) }}</span>
      </li>
    </ol>
  </div>
</template>

<style scoped lang="scss">
.citation-list {
  &__items {
    display: grid;
    gap: 6px;
    padding-left: 18px;
    margin: 4px 0 0;
    font-size: 12px;
  }

  &__item {
    color: var(--ap-text-primary);
  }

  &__name {
    margin-right: 8px;
  }

  &__meta {
    margin-right: 8px;
    color: var(--ap-text-secondary);
  }
}
</style>
