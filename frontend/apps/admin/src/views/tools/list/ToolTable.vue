<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElBadge, ElButton, ElTableColumn } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { RouterLink, type RouteLocationRaw } from 'vue-router';
import type { ToolListItem } from '@/api/tools';
import CursorTable from '@/components/common/CursorTable.vue';
import EmptyState from '@/components/common/EmptyState.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import type { CursorList } from '@/composables/useCursorList';
import { ROUTE_NAMES } from '@/router/routes';
import ToolStateTag from '../ToolStateTag.vue';
import type { ToolRef } from './useToolActions';

/**
 * 工具列表（toolhub-v1.md 12.2、executor-v1.md 11.3、store-v1.md 12.2）：名称链接到详情，从仓库装的在后面标
 * 「仓库」，有更高的版本时标「有新版本」；类型是 MCP、函数或技能；地址只显示源（只有 MCP 工具有，别的留空）；
 * 待复核大于 0 时是数字徽标。
 * manageable 时出现行操作：同步（只有 MCP 工具有）、停用或启用（已吊销的没有）、删除。空态在 creatable 时附「注册」。
 */
defineOptions({ name: 'ToolTable' });

withDefaults(
  defineProps<{
    list: CursorList<ToolListItem>;
    /** 行操作（tool.manage） */
    manageable?: boolean;
    /** 空态里附「注册」 */
    creatable?: boolean;
    /** 正在同步、启用或拉引用的工具 */
    busy?: ReadonlySet<string>;
  }>(),
  { manageable: false, creatable: false, busy: () => new Set<string>() },
);

const emit = defineEmits<{
  create: [];
  sync: [tool: ToolRef];
  toggle: [tool: ToolRef];
  remove: [tool: ToolRef];
}>();

const { t } = useI18n();

function detailRoute(toolId: string): RouteLocationRaw {
  return { name: ROUTE_NAMES.toolDetail, params: { toolId } };
}
</script>

<template>
  <CursorTable class="tool-table" :list="list" row-key="id">
    <!-- @vue-generic {ToolListItem} -->
    <ElTableColumn :label="t('tools.columns.name')" min-width="200">
      <template #default="{ row }">
        <div v-if="row.id" class="tool-table__title">
          <RouterLink class="tool-table__name" :to="detailRoute(row.id)">
            {{ row.name }}
          </RouterLink>
          <StatusTag v-if="row.source === 'store'" :label="t('toolPackage.source')" />
          <StatusTag
            v-if="row.update_available"
            tone="warning"
            :label="t('toolPackage.updateAvailable')"
          />
        </div>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {ToolListItem} -->
    <ElTableColumn :label="t('tools.columns.type')" width="90">
      <template #default="{ row }">{{ row.type ? t(`tools.types.${row.type}`) : '' }}</template>
    </ElTableColumn>
    <!-- @vue-generic {ToolListItem} -->
    <ElTableColumn :label="t('tools.columns.origin')" min-width="220" show-overflow-tooltip>
      <template #default="{ row }">
        <code v-if="row.type === 'mcp'" class="tool-table__origin">
          {{ row.server_origin || EMPTY_VALUE }}
        </code>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {ToolListItem} -->
    <ElTableColumn :label="t('tools.columns.status')" width="110">
      <template #default="{ row }">
        <ToolStateTag :status="row.status" :sync-status="row.sync_status" />
      </template>
    </ElTableColumn>
    <ElTableColumn
      prop="operation_count"
      :label="t('tools.columns.operations')"
      width="90"
      align="right"
    />
    <!-- @vue-generic {ToolListItem} -->
    <ElTableColumn :label="t('tools.columns.pending')" width="90" align="center">
      <template #default="{ row }">
        <ElBadge
          v-if="(row.pending_review_count ?? 0) > 0"
          class="tool-table__pending"
          type="warning"
          :value="row.pending_review_count"
          :aria-label="t('tools.columns.pending')"
        />
      </template>
    </ElTableColumn>
    <!-- @vue-generic {ToolListItem} -->
    <ElTableColumn :label="t('tools.columns.lastSynced')" width="180">
      <template #default="{ row }">{{ formatDateTime(row.last_synced_at) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {ToolListItem} -->
    <ElTableColumn v-if="manageable" :label="t('tools.columns.actions')" width="170" fixed="right">
      <template #default="{ row }">
        <div v-if="row.id" class="tool-table__actions">
          <ElButton
            v-if="row.status !== 'revoked' && row.type === 'mcp'"
            link
            type="primary"
            :disabled="busy.has(row.id)"
            @click="emit('sync', row)"
          >
            {{ t('tools.actions.sync') }}
          </ElButton>
          <ElButton
            v-if="row.status !== 'revoked'"
            link
            type="primary"
            :disabled="busy.has(row.id)"
            @click="emit('toggle', row)"
          >
            {{ t(row.status === 'disabled' ? 'tools.actions.enable' : 'tools.actions.disable') }}
          </ElButton>
          <ElButton link type="danger" :disabled="busy.has(row.id)" @click="emit('remove', row)">
            {{ t('tools.actions.delete') }}
          </ElButton>
        </div>
      </template>
    </ElTableColumn>
    <template #empty>
      <EmptyState v-if="list.error" :text="t('common.loadFailed')">
        <ElButton link type="primary" @click="list.reload()">{{ t('common.retry') }}</ElButton>
      </EmptyState>
      <EmptyState v-else-if="creatable" :text="t('tools.empty')">
        <ElButton type="primary" @click="emit('create')">{{ t('tools.register') }}</ElButton>
      </EmptyState>
      <EmptyState v-else :text="t('tools.empty')" />
    </template>
  </CursorTable>
</template>

<style scoped lang="scss">
.tool-table {
  &__title {
    display: flex;
    flex-wrap: wrap;
    gap: 2px 6px;
    align-items: center;
  }

  &__name {
    font-weight: 500;
    color: var(--el-color-primary);
    text-decoration: none;

    &:hover {
      text-decoration: underline;
    }
  }

  &__origin {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }

  &__actions {
    display: flex;
    flex-wrap: wrap;
    gap: 0 4px;
    align-items: center;
  }
}
</style>
