<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElTableColumn } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { RouterLink } from 'vue-router';
import type { StorePackageItem } from '@/api/store';
import CursorTable from '@/components/common/CursorTable.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import type { CursorList } from '@/composables/useCursorList';
import RiskTag from '../package/RiskTag.vue';
import PackageIcon from './PackageIcon.vue';
import { storePackageRoute } from './storeRoute';

/**
 * 仓库里的包（store-v1.md 12.1）：图标、名称和摘要（链接到包详情）、发布者、类型、风险等级、最新版本、
 * 发布时间，装过的标「已安装」，目录里有更高的正式版时标「有新版本」。
 */
defineOptions({ name: 'StoreTable' });

defineProps<{
  list: CursorList<StorePackageItem>;
}>();

const { t } = useI18n();
</script>

<template>
  <CursorTable class="store-table" :list="list" :empty-text="t('toolStore.empty')" row-key="id">
    <!-- @vue-generic {StorePackageItem} -->
    <ElTableColumn :label="t('toolStore.columns.name')" min-width="320">
      <template #default="{ row }">
        <div v-if="row.id" class="store-table__package">
          <PackageIcon
            :package-id="row.id"
            :type="row.type"
            :version="row.latest_version"
            :has-icon="row.has_icon"
          />
          <span class="store-table__text">
            <RouterLink class="store-table__name" :to="storePackageRoute(row.id)">
              {{ row.display_name }}
            </RouterLink>
            <span class="store-table__summary" :title="row.summary">{{ row.summary }}</span>
          </span>
        </div>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {StorePackageItem} -->
    <ElTableColumn :label="t('toolStore.columns.publisher')" min-width="140" show-overflow-tooltip>
      <template #default="{ row }">{{ row.publisher?.display_name }}</template>
    </ElTableColumn>
    <!-- @vue-generic {StorePackageItem} -->
    <ElTableColumn :label="t('toolStore.columns.type')" width="80">
      <template #default="{ row }">{{ row.type ? t(`tools.types.${row.type}`) : '' }}</template>
    </ElTableColumn>
    <!-- @vue-generic {StorePackageItem} -->
    <ElTableColumn :label="t('toolPackage.risk')" width="100">
      <template #default="{ row }"><RiskTag :risk="row.risk" /></template>
    </ElTableColumn>
    <!-- @vue-generic {StorePackageItem} -->
    <ElTableColumn :label="t('toolStore.columns.latest')" width="120" show-overflow-tooltip>
      <template #default="{ row }">{{ row.latest_version ?? EMPTY_VALUE }}</template>
    </ElTableColumn>
    <!-- @vue-generic {StorePackageItem} -->
    <ElTableColumn :label="t('toolStore.columns.publishedAt')" width="180">
      <template #default="{ row }">{{ row.id ? formatDateTime(row.updated_at) : '' }}</template>
    </ElTableColumn>
    <!-- @vue-generic {StorePackageItem} -->
    <ElTableColumn :label="t('toolStore.columns.status')" width="140">
      <template #default="{ row }">
        <StatusTag
          v-if="row.update_available"
          tone="warning"
          :label="t('toolPackage.updateAvailable')"
        />
        <StatusTag v-else-if="row.installed" tone="success" :label="t('toolStore.installed')" />
      </template>
    </ElTableColumn>
  </CursorTable>
</template>

<style scoped lang="scss">
.store-table {
  &__package {
    display: flex;
    gap: 12px;
    align-items: center;
    min-width: 0;
  }

  &__text {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }

  &__name {
    font-weight: 500;
    color: var(--el-color-primary);
    text-decoration: none;

    &:hover {
      text-decoration: underline;
    }
  }

  &__summary {
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 13px;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }
}
</style>
