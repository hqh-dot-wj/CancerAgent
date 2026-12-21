<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElProgress, ElTableColumn, ElTooltip } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { MigrationOut, MigrationStatus } from '@/api/knowledgeSpaces';
import CursorTable from '@/components/common/CursorTable.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useModelCatalog } from '@/components/model';
import type { CursorList } from '@/composables/useCursorList';
import MigrationActions from './MigrationActions.vue';
import MigrationEval from './MigrationEval.vue';
import { MIGRATION_STATUS_TONE, progressPercent, sweepShown } from './migrationRules';

/** 迁移列表：发起时间、从 → 到、状态（失败时悬停看原因）、进度、评测；有 edit 时才有操作列 */
defineProps<{
  list: CursorList<MigrationOut>;
  kbId: string;
  editable: boolean;
}>();

const emit = defineEmits<{
  force: [migration: MigrationOut];
  acted: [];
}>();

const { t, te } = useI18n();
const catalog = useModelCatalog();

// ElTableColumn 收集列定义时会拿空行 {} 调一次插槽，字段都可能缺
function statusText(status: MigrationStatus | undefined): string {
  return status ? t(`knowledge.migrationStatus.${status}`) : '';
}

function failureText(row: Pick<MigrationOut, 'error_code' | 'error_detail'>): string {
  const code = row.error_code ?? '';
  const own = `kbSpaces.failure.${code}`;
  const shared = `knowledge.documentErrors.${code}`;
  const text = te(own) ? t(own) : te(shared) ? t(shared) : code;
  return row.error_detail ? `${text} · ${row.error_detail}` : text;
}

function progressText(row: Pick<MigrationOut, 'done_chunks' | 'total_chunks'>): string {
  return t('kbSpaces.progress', { done: row.done_chunks ?? 0, total: row.total_chunks ?? 0 });
}

function progressStatus(status: MigrationStatus | undefined): 'exception' | undefined {
  return status === 'failed' ? 'exception' : undefined;
}
</script>

<template>
  <CursorTable :list="list" :empty-text="t('kbSpaces.empty')" row-key="id">
    <!-- @vue-generic {MigrationOut} -->
    <ElTableColumn :label="t('kbSpaces.fields.createdAt')" width="180">
      <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {MigrationOut} -->
    <ElTableColumn :label="t('kbSpaces.fields.spaces')" min-width="200">
      <template #default="{ row }">
        {{ catalog.spaceLabel(row.from_space_id) }} → {{ catalog.spaceLabel(row.to_space_id) }}
      </template>
    </ElTableColumn>
    <!-- @vue-generic {MigrationOut} -->
    <ElTableColumn :label="t('kbSpaces.fields.status')" width="110">
      <template #default="{ row }">
        <ElTooltip :content="failureText(row)" :disabled="!row.error_code" placement="top">
          <StatusTag :tone="MIGRATION_STATUS_TONE[row.status]" :label="statusText(row.status)" />
        </ElTooltip>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {MigrationOut} -->
    <ElTableColumn :label="t('kbSpaces.fields.progress')" min-width="200">
      <template #default="{ row }">
        <ElProgress
          :percentage="progressPercent(row.done_chunks, row.total_chunks)"
          :status="progressStatus(row.status)"
          :show-text="false"
        />
        <div class="migration-table__progress">
          <span>{{ progressText(row) }}</span>
          <span v-if="sweepShown(row)">{{ t('kbSpaces.sweepRound', { n: row.sweep_round }) }}</span>
        </div>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {MigrationOut} -->
    <ElTableColumn :label="t('kbSpaces.fields.eval')" min-width="200">
      <template #default="{ row }">
        <MigrationEval :migration="row" />
      </template>
    </ElTableColumn>
    <!-- @vue-generic {MigrationOut} -->
    <ElTableColumn v-if="editable" :label="t('kbSpaces.fields.actions')" min-width="180">
      <template #default="{ row }">
        <MigrationActions
          :kb-id="kbId"
          :migration="row"
          @force="(migration) => emit('force', migration)"
          @acted="emit('acted')"
        />
      </template>
    </ElTableColumn>
  </CursorTable>
</template>

<style scoped lang="scss">
.migration-table__progress {
  display: flex;
  gap: 8px;
  margin-top: 4px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--ap-text-secondary);
}
</style>
