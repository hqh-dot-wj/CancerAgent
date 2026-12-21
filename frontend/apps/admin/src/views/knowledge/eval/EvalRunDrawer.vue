<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElDrawer, ElTable, ElTableColumn, ElTag, vLoading } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type CaseResultOut,
  type EvalRunBriefOut,
  type EvalRunOut,
  getEvalRun,
} from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import StatusTag from '@/components/common/StatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { listAllEvalCases, percent, RUN_TONE, runErrorText } from './evalFormat';

/** 一次评测的逐条结果：问题按 case_id 对到当前的评测集，用例删掉了就显示「用例已删除」 */
const props = defineProps<{
  kbId: string;
  run: EvalRunBriefOut;
}>();

const visible = defineModel<boolean>({ required: true });

const { t, te } = useI18n();
const detail = shallowRef<EvalRunOut>();
const questions = shallowRef(new Map<string, string>());
const load = useLatestLoad({ onError: showProblem });

const shown = computed<EvalRunBriefOut>(() =>
  detail.value?.id === props.run.id ? detail.value : props.run,
);
const rows = computed<CaseResultOut[]>(() =>
  detail.value?.id === props.run.id ? (detail.value.report?.per_case ?? []) : [],
);
const failure = computed(() =>
  shown.value.status === 'failed' ? runErrorText(shown.value.error_code, { t, te }) : '',
);

async function fetchDetail(signal: AbortSignal) {
  const [run, cases] = await Promise.all([
    getEvalRun(props.kbId, props.run.id, signal),
    listAllEvalCases(props.kbId, signal),
  ]);
  return { run, questions: new Map(cases.map((item) => [item.id, item.question])) };
}

function reload(): Promise<void> {
  return load.run(fetchDetail, (result) => {
    detail.value = result.run;
    questions.value = result.questions;
  });
}

watch(
  () => [visible.value, props.run.id] as const,
  ([open]) => {
    if (open) {
      void reload();
    }
  },
  { immediate: true },
);

function question(caseId: string | undefined): string | undefined {
  return caseId ? questions.value.get(caseId) : undefined;
}
</script>

<template>
  <ElDrawer v-model="visible" size="720px" append-to-body destroy-on-close>
    <template #header="{ titleId }">
      <div class="eval-run-drawer__head">
        <h2 :id="titleId" class="eval-run-drawer__title">{{ formatDateTime(shown.created_at) }}</h2>
        <StatusTag
          :tone="RUN_TONE[shown.status]"
          :label="t(`knowledge.evalRunStatus.${shown.status}`)"
        />
        <span v-if="failure" class="eval-run-drawer__error">{{ failure }}</span>
      </div>
    </template>
    <div v-loading="load.loading">
      <ElTable :data="rows" :empty-text="t('kbRetrieval.runs.noCaseResults')" row-key="case_id">
        <ElTableColumn :label="t('kbRetrieval.runs.question')" min-width="260">
          <template #default="{ row }">
            <span v-if="question(row.case_id)">{{ question(row.case_id) }}</span>
            <span v-else class="eval-run-drawer__muted">{{
              t('kbRetrieval.runs.caseDeleted')
            }}</span>
          </template>
        </ElTableColumn>
        <ElTableColumn :label="t('kbRetrieval.runs.recall')" width="110">
          <template #default="{ row }">{{ percent(row.recall_at_5) }}</template>
        </ElTableColumn>
        <ElTableColumn :label="t('kbRetrieval.runs.firstHitRank')" width="120">
          <template #default="{ row }">{{ row.first_hit_rank ?? EMPTY_VALUE }}</template>
        </ElTableColumn>
        <ElTableColumn :label="t('kbRetrieval.runs.errors')" min-width="160">
          <template #default="{ row }">
            <span class="eval-run-drawer__tags">
              <ElTag v-for="error in row.errors ?? []" :key="error" type="warning" size="small">
                {{ error }}
              </ElTag>
            </span>
          </template>
        </ElTableColumn>
      </ElTable>
    </div>
  </ElDrawer>
</template>

<style scoped lang="scss">
.eval-run-drawer {
  &__head {
    display: flex;
    flex: 1;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }

  &__title {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ap-text-primary);
  }

  &__error {
    font-size: 13px;
    color: var(--el-color-danger);
  }

  &__muted {
    color: var(--ap-text-secondary);
  }

  &__tags {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 4px;
  }
}
</style>
