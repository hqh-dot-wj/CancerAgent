<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElTableColumn } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { StoreVersionItem, StoreVersionStatus } from '@/api/store';
import StatusTag from '@/components/common/StatusTag.vue';
import type { StatusTone } from '@/components/common/types';
import HubTable from '@/views/models/shared/HubTable.vue';
import RiskTag from '../package/RiskTag.vue';

/**
 * 包的全部版本（store-v1.md 12.1）：版本号、风险等级、状态、发布时间，装着的那一版标「已安装」；
 * 点一行，侧栏和说明换成那个版本的。
 */
defineOptions({ name: 'StoreVersionTable' });

const props = defineProps<{
  versions: readonly StoreVersionItem[];
  /** 装着的版本；没装过不传 */
  installed?: string;
}>();

const selected = defineModel<string>({ required: true });

const STATUS_TONES: Readonly<Record<StoreVersionStatus, StatusTone>> = {
  published: 'success',
  withdrawn: 'info',
  revoked: 'danger',
};

const { t } = useI18n();

function rowClass({ row }: { row: StoreVersionItem }): string {
  return row.version === selected.value ? 'store-versions__row is-selected' : 'store-versions__row';
}
</script>

<template>
  <HubTable
    class="store-versions"
    :rows="props.versions"
    :loading="false"
    :failed="false"
    :empty-text="t('toolPackage.versions.empty')"
    row-key="version"
    :row-class-name="rowClass"
    @row-click="selected = $event.version"
  >
    <!-- @vue-generic {StoreVersionItem} -->
    <ElTableColumn :label="t('toolPackage.versions.columns.version')" min-width="160">
      <template #default="{ row }">
        <span v-if="row.version" class="store-versions__number">
          {{ row.version }}
          <StatusTag v-if="row.prerelease" :label="t('toolPackage.prerelease')" />
          <StatusTag
            v-if="row.version === installed"
            tone="success"
            :label="t('toolStore.installed')"
          />
        </span>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {StoreVersionItem} -->
    <ElTableColumn :label="t('toolPackage.risk')" width="100">
      <template #default="{ row }"><RiskTag :risk="row.risk" /></template>
    </ElTableColumn>
    <!-- @vue-generic {StoreVersionItem} -->
    <ElTableColumn :label="t('toolStore.columns.status')" width="110">
      <template #default="{ row }">
        <StatusTag
          v-if="row.status"
          :tone="STATUS_TONES[row.status]"
          :label="t(`toolStore.detail.versionStatus.${row.status}`)"
        />
      </template>
    </ElTableColumn>
    <!-- @vue-generic {StoreVersionItem} -->
    <ElTableColumn :label="t('toolStore.columns.publishedAt')" width="180">
      <template #default="{ row }">
        {{ row.version ? formatDateTime(row.published_at) : '' }}
      </template>
    </ElTableColumn>
  </HubTable>
</template>

<style scoped lang="scss">
.store-versions__number {
  display: inline-flex;
  gap: 6px;
  align-items: center;
}

// HubTable 把 class 给了里面的 ElTable，本组件的作用域在它外面那层
:deep(.store-versions__row) {
  cursor: pointer;
}

:deep(.store-versions__row.is-selected) {
  --el-table-tr-bg-color: var(--el-color-primary-light-9);
}
</style>
