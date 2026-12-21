<script setup lang="ts">
import { watch } from 'vue';
import { listEvalCases } from '@/api/knowledgeRetrieval';
import { useCursorList } from '@/composables/useCursorList';
import { type KnowledgeTabProps, useTabActive } from '../tabs';
import EvalCaseSection from './EvalCaseSection.vue';
import EvalRunSection from './EvalRunSection.vue';
import MissedQueriesSection from './MissedQueriesSection.vue';

/**
 * 评测页签（要 view）：评测作业、评测集（含 AI 合成）、待优化问题回流池。
 */
defineOptions({ name: 'KnowledgeEvalTab' });
const props = defineProps<KnowledgeTabProps>();
defineEmits<{ changed: [] }>();

const tabActive = useTabActive('eval');
const cases = useCursorList((cursor) => listEvalCases(props.kb.id, cursor));

watch(tabActive, (shown) => {
  if (shown) {
    void cases.reload();
  }
});
</script>

<template>
  <div class="eval-tab">
    <EvalRunSection :kb="kb" :case-total="cases.total" />
    <EvalCaseSection :kb="kb" :cases="cases" />
    <MissedQueriesSection :kb="kb" />
  </div>
</template>

<style scoped lang="scss">
.eval-tab {
  display: flex;
  flex-direction: column;
  gap: 32px;
}
</style>
