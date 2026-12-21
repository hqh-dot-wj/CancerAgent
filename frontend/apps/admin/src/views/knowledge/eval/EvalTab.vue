<script setup lang="ts">
import { watch } from 'vue';
import { listEvalCases } from '@/api/knowledgeRetrieval';
import { useCursorList } from '@/composables/useCursorList';
import { type KnowledgeTabProps, useTabActive } from '../tabs';
import EvalCaseSection from './EvalCaseSection.vue';
import EvalRunSection from './EvalRunSection.vue';

/**
 * 评测页签（要 view）：上半部分是评测作业，下半部分是评测集。
 * 命中测试页签里「加入评测集」会新增用例：切回本页签时刷新一次评测集。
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
  </div>
</template>

<style scoped lang="scss">
.eval-tab {
  display: flex;
  flex-direction: column;
  gap: 32px;
}
</style>
