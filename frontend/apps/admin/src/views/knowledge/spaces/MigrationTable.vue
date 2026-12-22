<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElTableColumn, ElTooltip } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { MigrationOut, MigrationStatus } from '@/api/knowledgeSpaces';
import CursorTable from '@/components/common/CursorTable.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useModelCatalog } from '@/components/model';
import type { CursorList } from '@/composables/useCursorList';
import MigrationActions from './MigrationActions.vue';
import MigrationEval from './MigrationEval.vue';
import MigrationProgress from './MigrationProgress.vue';
import { MIGRATION_STATUS_TONE, migrationFailureText } from './migrationRules';

/**
 * 迁移列表：发起时间、从 → 到、状态（失败时悬停看原因）、进度（速率、预计剩余、花费）、评测；
 * 有 edit 时才有操作列。点行打开详情（emit open），点操作按钮不算点行。
 */
defineProps<{
  list: CursorList<MigrationOut>;
  kbId: string;
  editable: boolean;
}>();

const emit = defineEmits<{
  force: [migration: MigrationOut];
  acted: [];
  open: [migration: MigrationOut];
}>();

const { t, te } = useI18n();
const catalog = useModelCatalog();

// ElTableColumn 收集列定义时会拿空行 {} 调一次插槽，字段都可能缺
function statusText(status: MigrationStatus | undefined): string {
  return status ? t(`knowledge.migrationStatus.${status}`) : '';
}

function failureText(row: Pick<MigrationOut, 'error_code' | 'error_detail'>): string {
  return migrationFailureText(row, { t, te });
}
</script>

<template>
  <div class="migration-table">
    <CursorTable
      :list="list"
      :empty-text="t('kbSpaces.empty')"
      row-key="id"
      @row-click="(row: MigrationOut) => emit('open', row)"
    >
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
      <ElTableColumn :label="t('kbSpaces.fields.progress')" min-width="240">
        <template #default="{ row }">
          <MigrationProgress :migration="row" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {MigrationOut} -->
      <ElTableColumn :label="t('kbSpaces.fields.eval')" min-width="260">
        <template #default="{ row }">
          <MigrationEval :migration="row" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {MigrationOut} -->
      <ElTableColumn v-if="editable" :label="t('kbSpaces.fields.actions')" min-width="180">
        <template #default="{ row }">
          <div @click.stop>
            <MigrationActions
              :kb-id="kbId"
              :migration="row"
              @force="(migration) => emit('force', migration)"
              @acted="emit('acted')"
            />
          </div>
        </template>
      </ElTableColumn>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.migration-table :deep(.el-table__row) {
  cursor: pointer;
}
</style>
