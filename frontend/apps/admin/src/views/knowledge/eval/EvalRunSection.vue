<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import type { EvalRunBriefOut, RetrievalOptions } from '@/api/knowledgeRetrieval';
import StatusTag from '@/components/common/StatusTag.vue';
import { kbAllows, useTabActive } from '../tabs';
import EvalReadouts from './EvalReadouts.vue';
import EvalRunDrawer from './EvalRunDrawer.vue';
import EvalRunParams from './EvalRunParams.vue';
import EvalRunTable from './EvalRunTable.vue';
import EvalTrend from './EvalTrend.vue';
import { RUN_TONE } from './evalFormat';
import { useEvalRuns } from './useEvalRuns';

/**
 * 评测作业：最近一次成功的读数（较上次）、趋势（两次成功以上才画）、
 * 「运行评测」「带参数运行」（要 edit；有未结束的作业或没有用例时不可点）、历史表格。
 * 提交后每 3 秒轮询到结束；页签切走时暂停，切回来时刷新一次。
 */
const props = defineProps<{
  kb: KnowledgeBaseOut;
  /** 评测集的用例数：为 0 时不能运行 */
  caseTotal: number;
}>();

const { t } = useI18n();
const tabActive = useTabActive('eval');
const { list, succeeded, latest, previous, active, loaded, submitting, submit } = useEvalRuns(
  () => props.kb.id,
  tabActive,
);

const editable = computed(() => kbAllows(props.kb, 'edit'));
const runBlocked = computed(() => Boolean(active.value) || props.caseTotal === 0);
const hasRuns = computed(() => list.items.length > 0 || list.hasPrev || Boolean(list.error));
const drawerOpen = ref(false);
const paramsOpen = ref(false);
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

async function runWith(options: RetrievalOptions | null): Promise<void> {
  if (await submit(options)) {
    paramsOpen.value = false;
  }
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
        <template v-if="editable">
          <ElButton plain :disabled="runBlocked" @click="paramsOpen = true">
            {{ t('kbRetrieval.runs.runWithOptions') }}
          </ElButton>
          <ElButton type="primary" :disabled="runBlocked" :loading="submitting" @click="submit()">
            {{ t('kbRetrieval.runs.run') }}
          </ElButton>
        </template>
      </div>
    </header>
    <EvalReadouts v-if="loaded" :run="latest" :previous="previous" />
    <EvalTrend v-if="succeeded.length > 1" :runs="succeeded" />
    <EvalRunTable v-if="hasRuns" :list="list" @open="openRun" />
    <EvalRunDrawer v-if="current" v-model="drawerOpen" :kb-id="kb.id" :run="current" />
    <EvalRunParams
      v-if="editable"
      v-model="paramsOpen"
      :kb="kb"
      :submitting="submitting"
      @run="runWith"
    />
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

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
