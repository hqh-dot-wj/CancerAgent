<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import type { EvalRunBriefOut } from '@/api/knowledgeRetrieval';
import StatusTag from '@/components/common/StatusTag.vue';
import { kbAllows, useTabActive } from '../tabs';
import EvalReadouts from './EvalReadouts.vue';
import EvalRunDrawer from './EvalRunDrawer.vue';
import EvalRunTable from './EvalRunTable.vue';
import { RUN_TONE } from './evalFormat';
import { useEvalRuns } from './useEvalRuns';

/**
 * 评测作业：最近一次成功的读数、「运行评测」（要 edit；有未结束的作业或没有用例时不可点）、历史表格。
 * 提交后每 3 秒轮询到结束；页签切走时暂停，切回来时刷新一次。
 */
const props = defineProps<{
  kb: KnowledgeBaseOut;
  /** 评测集的用例数：为 0 时不能运行 */
  caseTotal: number;
}>();

const { t } = useI18n();
const tabActive = useTabActive('eval');
const { list, latest, active, loaded, submitting, submit } = useEvalRuns(
  () => props.kb.id,
  tabActive,
);

const editable = computed(() => kbAllows(props.kb, 'edit'));
const hasRuns = computed(() => list.items.length > 0 || list.hasPrev || Boolean(list.error));
const drawerOpen = ref(false);
const current = shallowRef<EvalRunBriefOut>();

watch(tabActive, (shown) => {
  if (shown) {
    void list.reload();
  }
});

function openRun(run: EvalRunBriefOut): void {
  current.value = run;
  drawerOpen.value = true;
}
</script>

<template>
  <section class="eval-runs">
    <header class="eval-runs__head">
      <h3 class="eval-runs__title">{{ t('kbRetrieval.runs.title') }}</h3>
      <div class="eval-runs__actions">
        <StatusTag
          v-if="active"
          :tone="RUN_TONE[active.status]"
          :label="t(`knowledge.evalRunStatus.${active.status}`)"
        />
        <ElButton
          v-if="editable"
          type="primary"
          :disabled="Boolean(active) || caseTotal === 0"
          :loading="submitting"
          @click="submit"
        >
          {{ t('kbRetrieval.runs.run') }}
        </ElButton>
      </div>
    </header>
    <EvalReadouts v-if="loaded" :run="latest" />
    <EvalRunTable v-if="hasRuns" :list="list" @open="openRun" />
    <EvalRunDrawer v-if="current" v-model="drawerOpen" :kb-id="kb.id" :run="current" />
  </section>
</template>

<style scoped lang="scss">
.eval-runs {
  display: flex;
  flex-direction: column;
  gap: 16px;

  &__head {
    display: flex;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
  }

  &__title {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__actions {
    display: flex;
    gap: 12px;
    align-items: center;
  }
}
</style>
