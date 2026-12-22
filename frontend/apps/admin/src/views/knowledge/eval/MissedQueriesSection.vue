<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElButton, ElOption, ElSelect, ElTableColumn } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import {
  deleteMissedQuery,
  listMissedQueries,
  type MissedQueryOut,
  type MissedQueryStatus,
  updateMissedQueryStatus,
} from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import CursorTable from '@/components/common/CursorTable.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useCursorList } from '@/composables/useCursorList';
import { kbAllows, useDiagnoseBridge, useTabActive } from '../tabs';

const SCORE_DIGITS = 3;
const STATUSES: readonly MissedQueryStatus[] = ['open', 'resolved', 'ignored'];

defineOptions({ name: 'MissedQueriesSection' });

const props = defineProps<{
  kb: KnowledgeBaseOut;
}>();

const { t } = useI18n();
const editable = computed(() => kbAllows(props.kb, 'edit'));
const statusFilter = ref<MissedQueryStatus | undefined>('open');
const diagnoseBridge = useDiagnoseBridge();
const tabActive = useTabActive('eval');

const list = useCursorList((cursor) =>
  listMissedQueries(props.kb.id, { status: statusFilter.value, cursor }),
);

watch(statusFilter, () => {
  void list.reset();
});

watch(tabActive, (shown) => {
  if (shown) {
    void list.reload();
  }
});

function statusTone(status: MissedQueryStatus | undefined): 'warning' | 'success' | 'info' {
  if (status === 'resolved') {
    return 'success';
  }
  return status === 'ignored' ? 'info' : 'warning';
}

function formatScore(score: number | null | undefined): string {
  return typeof score === 'number' ? score.toFixed(SCORE_DIGITS) : EMPTY_VALUE;
}

async function markStatus(row: MissedQueryOut, next: MissedQueryStatus): Promise<void> {
  try {
    await updateMissedQueryStatus(props.kb.id, row.id, next);
    await list.reload();
  } catch (error) {
    showProblem(error);
  }
}

async function remove(row: MissedQueryOut): Promise<void> {
  try {
    await deleteMissedQuery(props.kb.id, row.id);
    await list.reload();
  } catch (error) {
    showProblem(error);
  }
}

function jumpDiagnose(row: MissedQueryOut): void {
  if (row.query_text) {
    diagnoseBridge?.diagnose(row.query_text);
  }
}
</script>

<template>
  <section class="missed-queries">
    <header class="missed-queries__head">
      <h3 class="missed-queries__title">{{ t('kbRetrieval.missed.title') }}</h3>
      <ElSelect
        v-model="statusFilter"
        class="missed-queries__filter"
        clearable
        :placeholder="t('kbRetrieval.missed.status')"
        :aria-label="t('kbRetrieval.missed.status')"
      >
        <ElOption
          v-for="item in STATUSES"
          :key="item"
          :value="item"
          :label="t(`kbRetrieval.missed.statuses.${item}`)"
        />
      </ElSelect>
    </header>
    <CursorTable :list="list" :empty-text="t('kbRetrieval.missed.empty')" row-key="id">
      <!-- @vue-generic {MissedQueryOut} -->
      <ElTableColumn :label="t('kbRetrieval.missed.query')" min-width="240">
        <template #default="{ row }">{{ row.query_text }}</template>
      </ElTableColumn>
      <!-- @vue-generic {MissedQueryOut} -->
      <ElTableColumn :label="t('kbRetrieval.missed.source')" width="100">
        <template #default="{ row }">
          <template v-if="row.source">{{ t(`kbRetrieval.missed.sources.${row.source}`) }}</template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {MissedQueryOut} -->
      <ElTableColumn :label="t('kbRetrieval.missed.occurrences')" width="90">
        <template #default="{ row }">{{ row.occurrences ?? 0 }}</template>
      </ElTableColumn>
      <!-- @vue-generic {MissedQueryOut} -->
      <ElTableColumn :label="t('kbRetrieval.missed.hitCount')" width="90">
        <template #default="{ row }">{{ row.hit_count ?? 0 }}</template>
      </ElTableColumn>
      <!-- @vue-generic {MissedQueryOut} -->
      <ElTableColumn :label="t('kbRetrieval.missed.topScore')" width="100">
        <template #default="{ row }">{{ formatScore(row.top_score) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {MissedQueryOut} -->
      <ElTableColumn :label="t('kbRetrieval.missed.status')" width="110">
        <template #default="{ row }">
          <StatusTag
            v-if="row.status"
            :tone="statusTone(row.status)"
            :label="t(`kbRetrieval.missed.statuses.${row.status}`)"
          />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {MissedQueryOut} -->
      <ElTableColumn :label="t('kbRetrieval.missed.firstSeen')" width="180">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {MissedQueryOut} -->
      <ElTableColumn :label="t('kbRetrieval.missed.lastSeen')" width="180">
        <template #default="{ row }">{{ formatDateTime(row.last_seen_at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {MissedQueryOut} -->
      <ElTableColumn :label="t('kbRetrieval.cases.actions')" width="240" fixed="right">
        <template #default="{ row }">
          <div v-if="row.id" class="missed-queries__actions">
            <ElButton v-if="diagnoseBridge" link type="primary" @click="jumpDiagnose(row)">
              {{ t('kbRetrieval.missed.diagnose') }}
            </ElButton>
            <template v-if="editable && row.status === 'open'">
              <ElButton link type="primary" @click="markStatus(row, 'resolved')">
                {{ t('kbRetrieval.missed.resolve') }}
              </ElButton>
              <ElButton link @click="markStatus(row, 'ignored')">
                {{ t('kbRetrieval.missed.ignore') }}
              </ElButton>
            </template>
            <ConfirmAction
              v-if="editable"
              :label="t('kbRetrieval.cases.delete')"
              :message="t('kbRetrieval.missed.deleteConfirm')"
              type="danger"
              link
              @confirm="remove(row)"
            />
          </div>
        </template>
      </ElTableColumn>
    </CursorTable>
  </section>
</template>

<style scoped lang="scss">
.missed-queries {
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

  &__filter {
    width: 150px;
  }

  &__actions {
    display: inline-flex;
    gap: 10px;
    align-items: center;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
