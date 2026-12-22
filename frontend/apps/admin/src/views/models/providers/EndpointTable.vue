<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElButton, ElTable, ElTableColumn, ElTooltip } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { EndpointOut } from '@/api/modelHub';
import ResourceStatusTag from '../shared/ResourceStatusTag.vue';

defineOptions({ name: 'EndpointTable' });

/**
 * 自建供应商的推理节点：按权重分流，各有并发上限。延迟、检查时间来自最近一次健康检查，
 * 检查失败的错误悬停在状态上。有 model.manage 时出现行操作：编辑、检查、停用 / 启用、删除。
 */
const props = withDefaults(
  defineProps<{
    endpoints: readonly EndpointOut[];
    /** 正在检查的节点 */
    checking?: ReadonlySet<string>;
    /** 正在启用的节点 */
    toggling?: ReadonlySet<string>;
  }>(),
  { checking: () => new Set<string>(), toggling: () => new Set<string>() },
);

const emit = defineEmits<{
  edit: [endpoint: EndpointOut];
  check: [endpoint: EndpointOut];
  toggle: [endpoint: EndpointOut];
  remove: [endpoint: EndpointOut];
}>();

const { t } = useI18n();
const { has } = useCan();
const rows = computed(() => [...props.endpoints]);
const canManage = computed(() => has('model.manage'));

function latencyText(row: Partial<EndpointOut>): string {
  const ms = row.last_latency_ms;
  return ms === null || ms === undefined
    ? EMPTY_VALUE
    : t('models.latency', { ms: Math.round(ms) });
}

function checkedText(row: Partial<EndpointOut>): string {
  return row.last_checked_at ? formatDateTime(row.last_checked_at) : EMPTY_VALUE;
}
</script>

<template>
  <ElTable
    class="endpoint-table"
    :data="rows"
    row-key="id"
    :empty-text="t('models.providers.endpoints.empty')"
  >
    <ElTableColumn
      prop="name"
      :label="t('models.providers.endpoints.columns.name')"
      min-width="110"
    />
    <ElTableColumn
      prop="base_url"
      :label="t('models.providers.endpoints.columns.baseUrl')"
      min-width="180"
      show-overflow-tooltip
    />
    <ElTableColumn
      prop="max_concurrency"
      :label="t('models.providers.endpoints.columns.maxConcurrency')"
      width="90"
    />
    <ElTableColumn
      prop="weight"
      :label="t('models.providers.endpoints.columns.weight')"
      width="70"
    />
    <!-- @vue-generic {EndpointOut} -->
    <ElTableColumn :label="t('models.providers.endpoints.columns.status')" width="90">
      <template #default="{ row }">
        <ElTooltip v-if="row.last_error" :content="row.last_error" placement="top">
          <span class="endpoint-table__status">
            <ResourceStatusTag :status="row.status" />
          </span>
        </ElTooltip>
        <ResourceStatusTag v-else :status="row.status" />
      </template>
    </ElTableColumn>
    <!-- @vue-generic {EndpointOut} -->
    <ElTableColumn :label="t('models.providers.endpoints.columns.latency')" width="90">
      <template #default="{ row }">{{ latencyText(row) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {EndpointOut} -->
    <ElTableColumn :label="t('models.providers.endpoints.columns.checkedAt')" width="160">
      <template #default="{ row }">{{ checkedText(row) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {EndpointOut} -->
    <ElTableColumn
      v-if="canManage"
      :label="t('models.providers.endpoints.columns.actions')"
      width="190"
      fixed="right"
    >
      <template #default="{ row }">
        <div class="endpoint-table__actions">
          <ElButton link type="primary" @click="emit('edit', row)">
            {{ t('models.actions.edit') }}
          </ElButton>
          <ElButton link type="primary" :loading="checking.has(row.id)" @click="emit('check', row)">
            {{ t('models.actions.check') }}
          </ElButton>
          <ElButton
            link
            type="primary"
            :loading="toggling.has(row.id)"
            @click="emit('toggle', row)"
          >
            {{ t(row.status === 'disabled' ? 'models.actions.enable' : 'models.actions.disable') }}
          </ElButton>
          <ElButton link type="danger" @click="emit('remove', row)">
            {{ t('models.actions.delete') }}
          </ElButton>
        </div>
      </template>
    </ElTableColumn>
  </ElTable>
</template>

<style scoped lang="scss">
.endpoint-table {
  &__status {
    display: inline-flex;
    cursor: help;
  }

  &__actions {
    display: inline-flex;
    gap: 12px;
    align-items: center;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
