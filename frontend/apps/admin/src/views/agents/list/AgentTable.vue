<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElButton, ElTableColumn } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { RouterLink, type RouteLocationRaw } from 'vue-router';
import type { AgentListItem } from '@/api/agents';
import CursorTable from '@/components/common/CursorTable.vue';
import EmptyState from '@/components/common/EmptyState.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import type { CursorList } from '@/composables/useCursorList';
import { useUserNames } from '@/composables/useUserNames';
import { ROUTE_NAMES } from '@/router/routes';
import { kindKey } from './agentForm';

/**
 * 智能体列表：名称链接到详情页，下面一行是描述；版本列已发布写「v3」，草稿和当前版本不一致时接「有修改」，
 * 没发布过只写「未发布」；所有者显示姓名。空态在 creatable 时附「新建智能体」。
 */
defineOptions({ name: 'AgentTable' });

const props = defineProps<{
  list: CursorList<AgentListItem>;
  /** 空态里附「新建智能体」 */
  creatable?: boolean;
}>();

const emit = defineEmits<{
  create: [];
}>();

const { t } = useI18n();
const { nameOf } = useUserNames(() => props.list.items.map((row) => row.owner_id));

function detailRoute(agentId: string): RouteLocationRaw {
  return { name: ROUTE_NAMES.agentDetail, params: { agentId } };
}
</script>

<template>
  <div class="agent-table">
    <CursorTable :list="list" row-key="id">
      <!-- @vue-generic {AgentListItem} -->
      <ElTableColumn :label="t('agents.fields.name')" min-width="260">
        <template #default="{ row }">
          <RouterLink v-if="row.id" class="agent-table__name" :to="detailRoute(row.id)">
            {{ row.name }}
          </RouterLink>
          <div v-if="row.description" class="agent-table__description" :title="row.description">
            {{ row.description }}
          </div>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {AgentListItem} -->
      <ElTableColumn :label="t('agents.fields.kind')" width="100">
        <template #default="{ row }">{{ row.kind ? t(kindKey(row.kind)) : '' }}</template>
      </ElTableColumn>
      <!-- @vue-generic {AgentListItem} -->
      <ElTableColumn :label="t('agents.fields.version')" width="160">
        <template #default="{ row }">
          <span v-if="row.current_version" class="agent-table__version">
            {{ t('agents.version', { n: row.current_version.version }) }}
            <StatusTag
              v-if="row.has_unpublished_changes"
              tone="warning"
              :label="t('agents.changed')"
            />
          </span>
          <StatusTag v-else tone="info" :label="t('agents.unpublished')" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {AgentListItem} -->
      <ElTableColumn :label="t('agents.fields.owner')" min-width="140">
        <template #default="{ row }">{{ nameOf(row.owner_id) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {AgentListItem} -->
      <ElTableColumn :label="t('agents.fields.updatedAt')" width="180">
        <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
      </ElTableColumn>
      <template #empty>
        <EmptyState v-if="list.error" :text="t('common.loadFailed')">
          <ElButton link type="primary" @click="list.reload()">{{ t('common.retry') }}</ElButton>
        </EmptyState>
        <EmptyState v-else-if="creatable" :text="t('agents.empty')">
          <ElButton type="primary" @click="emit('create')">{{ t('agents.create') }}</ElButton>
        </EmptyState>
        <EmptyState v-else :text="t('agents.empty')" />
      </template>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.agent-table {
  &__name {
    font-weight: 500;
    color: var(--el-color-primary);
    text-decoration: none;

    &:hover {
      text-decoration: underline;
    }
  }

  &__description {
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 12px;
    line-height: 1.5;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }

  &__version {
    display: inline-flex;
    gap: 6px;
    align-items: center;
  }
}
</style>
