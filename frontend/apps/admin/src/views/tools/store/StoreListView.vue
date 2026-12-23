<script setup lang="ts">
import { ElButton, ElInput, ElOption, ElSelect, vLoading } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { listStorePackages, type RiskLevel } from '@/api/store';
import type { ToolType } from '@/api/toolFunctions';
import EmptyState from '@/components/common/EmptyState.vue';
import FilterBar from '@/components/common/FilterBar.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useDebounced } from '@/composables/useDebounced';
import { useToolStore } from '@/stores/toolStore';
import { TOOL_SEARCH_MAX_LENGTH } from '../list/toolForm';
import { RISK_LEVELS } from '../package/risk';
import { PACKAGE_TYPES } from './storeRoute';
import StoreTable from './StoreTable.vue';
import SyncStatus from './SyncStatus.vue';

/**
 * 仓库（/tools/store，要 tool.read；store-v1.md 12.1）：按名称、类型、风险等级筛选仓库里的包，游标翻页。
 * 页头右侧是目录的同步状态和「立即同步」，同步完重新拉列表。平台没有启用仓库时整页是一句空态。
 */
defineOptions({ name: 'StoreListView' });

const { t } = useI18n();
const toolStore = useToolStore();

const keyword = ref('');
const q = ref('');
const type = ref<ToolType | ''>('');
const risk = ref<RiskLevel | ''>('');
const search = useDebounced((value: string) => {
  q.value = value.trim();
});
const list = useCursorList(
  (cursor) =>
    listStorePackages({
      q: q.value || undefined,
      type: type.value || undefined,
      risk: risk.value || undefined,
      cursor,
    }),
  { immediate: false },
);
const failed = computed(() => toolStore.error !== undefined);

/** 侧边菜单问过一次；进来时再取一次，同步状态要新的。已经知道没启用就不问了 */
function open(): void {
  if (!toolStore.disabled) {
    void (toolStore.enabled ? toolStore.refresh() : toolStore.ensure());
  }
}

watch([q, type, risk], () => void list.reset());
watch(
  () => toolStore.enabled,
  (enabled) => {
    if (enabled) {
      void list.reset();
    }
  },
  { immediate: true },
);
open();
</script>

<template>
  <div v-if="toolStore.enabled" class="store-list">
    <PageHeader :title="t('menus.toolStore')">
      <template v-if="toolStore.status" #actions>
        <SyncStatus :status="toolStore.status" @synced="list.reload()" />
      </template>
    </PageHeader>
    <FilterBar>
      <ElInput
        v-model="keyword"
        :placeholder="t('toolStore.search')"
        :aria-label="t('toolStore.search')"
        :maxlength="TOOL_SEARCH_MAX_LENGTH"
        clearable
        @input="search.schedule"
        @change="search.flush"
        @clear="search.flush('')"
      />
      <ElSelect
        v-model="type"
        class="store-list__type"
        :placeholder="t('toolStore.columns.type')"
        :aria-label="t('toolStore.columns.type')"
        clearable
      >
        <ElOption
          v-for="value in PACKAGE_TYPES"
          :key="value"
          :value="value"
          :label="t(`tools.types.${value}`)"
        />
      </ElSelect>
      <ElSelect
        v-model="risk"
        class="store-list__risk"
        :placeholder="t('toolPackage.risk')"
        :aria-label="t('toolPackage.risk')"
        clearable
      >
        <ElOption v-for="value in RISK_LEVELS" :key="value" :value="value" :label="value" />
      </ElSelect>
    </FilterBar>
    <StoreTable :list="list" />
  </div>
  <div v-else v-loading="!toolStore.disabled && !failed" class="store-list is-blank">
    <PageHeader :title="t('menus.toolStore')" />
    <EmptyState v-if="toolStore.disabled" :text="t('toolStore.notEnabled')" />
    <EmptyState v-else-if="failed" :text="t('common.loadFailed')">
      <ElButton link type="primary" @click="open">{{ t('common.retry') }}</ElButton>
    </EmptyState>
  </div>
</template>

<style scoped lang="scss">
.store-list {
  &.is-blank {
    min-height: 240px;
  }
}
</style>
