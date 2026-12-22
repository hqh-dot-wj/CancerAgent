<script setup lang="ts">
import { problemCode, problemIssues } from '@agent-platform/api-client';
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElButton, ElMessage, ElTableColumn } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { type AgentOut, type AgentVersionOut, rollbackAgent } from '@/api/agents';
import { showProblem } from '@/api/problem';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import CursorTable from '@/components/common/CursorTable.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import type { CursorList } from '@/composables/useCursorList';
import type { Issue } from '@/workflow/dsl/types';
import { agentAllows } from '../tabs';
import RestoreDraftAction from './RestoreDraftAction.vue';

/**
 * 版本表（新的在前）：版本号（当前版本后接「当前」）、说明、发布人、发布时间和行操作。
 * 行操作：查看、对比（和当前草稿比）都有；回滚要 publish 且不是当前版本；覆盖草稿要 edit。
 * 回滚被拒（400 GRAPH_INVALID，问题指向那个版本的图）时 emit rejected，由页签弹窗列出问题。
 * 发布人用接口带的姓名（UserBrief），不再经 useUserNames 查；账号删了显示占位符。
 */
defineOptions({ name: 'VersionTable' });

const props = defineProps<{
  agent: AgentOut;
  list: CursorList<AgentVersionOut>;
}>();

const emit = defineEmits<{
  view: [version: AgentVersionOut];
  compare: [version: AgentVersionOut];
  rolledBack: [version: AgentVersionOut];
  rejected: [version: AgentVersionOut, issues: Issue[]];
  restored: [version: AgentVersionOut];
}>();

const GRAPH_INVALID = 'GRAPH_INVALID';

const { t } = useI18n();
const canPublish = computed(() => agentAllows(props.agent, 'publish'));
const canEdit = computed(() => agentAllows(props.agent, 'edit'));

async function rollback(version: AgentVersionOut): Promise<void> {
  await rollbackAgent(props.agent.id, version.id);
  ElMessage.success(t('agentVersions.toast.rolledBack', { version: version.version }));
  emit('rolledBack', version);
}

/** 被拒但没带问题时（不该出现）按普通错误提示 */
function onRollbackError(version: AgentVersionOut, error: unknown): void {
  const issues = problemCode(error) === GRAPH_INVALID ? problemIssues(error) : [];
  if (issues.length === 0) {
    showProblem(error);
    return;
  }
  emit('rejected', version, issues);
}
</script>

<template>
  <CursorTable :list="list" :empty-text="t('agentVersions.empty')" row-key="id">
    <!-- @vue-generic {AgentVersionOut} -->
    <ElTableColumn :label="t('agentVersions.fields.version')" width="140">
      <template #default="{ row }">
        <span class="version-table__version">
          {{ t('agentVersions.version', { version: row.version }) }}
          <StatusTag v-if="row.is_current" tone="success" :label="t('agentVersions.current')" />
        </span>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {AgentVersionOut} -->
    <ElTableColumn :label="t('agentVersions.fields.note')" min-width="240" show-overflow-tooltip>
      <template #default="{ row }">{{ row.note || EMPTY_VALUE }}</template>
    </ElTableColumn>
    <!-- @vue-generic {AgentVersionOut} -->
    <ElTableColumn :label="t('agentVersions.fields.publishedBy')" width="160">
      <template #default="{ row }">{{ row.published_by?.display_name ?? EMPTY_VALUE }}</template>
    </ElTableColumn>
    <!-- @vue-generic {AgentVersionOut} -->
    <ElTableColumn :label="t('agentVersions.fields.publishedAt')" width="180">
      <template #default="{ row }">{{ formatDateTime(row.published_at) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {AgentVersionOut} -->
    <ElTableColumn :label="t('agentVersions.fields.actions')" min-width="220">
      <template #default="{ row }">
        <div class="version-table__actions">
          <ElButton link type="primary" @click="emit('view', row)">
            {{ t('agentVersions.actions.view') }}
          </ElButton>
          <ElButton link type="primary" @click="emit('compare', row)">
            {{ t('agentVersions.actions.compare') }}
          </ElButton>
          <ConfirmAction
            v-if="canPublish && !row.is_current"
            :label="t('agentVersions.actions.rollback')"
            :message="t('agentVersions.confirm.rollback', { version: row.version })"
            type="primary"
            link
            @confirm="rollback(row)"
            @error="(error: unknown) => onRollbackError(row, error)"
          />
          <RestoreDraftAction
            v-if="canEdit"
            :agent-id="agent.id"
            :version="row"
            link
            @restored="emit('restored', row)"
          />
        </div>
      </template>
    </ElTableColumn>
  </CursorTable>
</template>

<style scoped lang="scss">
.version-table {
  &__version {
    display: inline-flex;
    gap: 6px;
    align-items: center;
  }

  &__actions {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;

    // ElButton 相邻时自带左外边距，这里统一用 gap
    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
