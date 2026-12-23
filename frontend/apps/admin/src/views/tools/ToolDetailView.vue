<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { ProblemDetailError } from '@agent-platform/api-client';
import { ElButton, ElTabPane, ElTabs, type TabPaneName, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute } from 'vue-router';
import { getTool, type ToolOut } from '@/api/tools';
import EmptyState from '@/components/common/EmptyState.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import ResourceGrantPanel from '@/components/grant/ResourceGrantPanel.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { ROUTE_NAMES } from '@/router/routes';
import OperationsTab from './detail/OperationsTab.vue';
import ReferencesTab from './detail/ReferencesTab.vue';
import SettingsTab from './detail/SettingsTab.vue';
import { isPackageTab, TAB_I18N, useToolTab, visibleTabs } from './detail/tabs';
import ToolHeader from './detail/ToolHeader.vue';
import CodeTab from './function/CodeTab.vue';
import VersionsTab from './function/VersionsTab.vue';
import PackageTab from './package/PackageTab.vue';
import { showToolProblem } from './problems';

const HTTP_NOT_FOUND = 404;

/**
 * 工具详情（/tools/:toolId?tab=…，要 tool.read；toolhub-v1.md 12.4、executor-v1.md 11.3、store-v1.md 12.2）：
 * 页头与读数、页签（每种工具有哪几个见 detail/tabs.ts），页签第一次打开才挂载。
 * 不存在或无权访问时接口 404，整页换成「不存在」。
 * 页头、页签改了工具（同步、启停、复核、保存设置、更换连接、发布、回滚、升级、切换版本）时重新拉；升级、
 * 切换没成时也重新拉，可能是这一页旧了。
 */
defineOptions({ name: 'ToolDetailView' });

const { t } = useI18n();
const { has } = useCan();
const route = useRoute();

const tool = shallowRef<ToolOut>();
const notFound = ref(false);
const load = useLatestLoad({ onError: onLoadError });
const toolId = computed(() => String(route.params.toolId ?? ''));
const tabs = computed(() => (tool.value ? visibleTabs(tool.value, has('tool.manage')) : []));
const active = useToolTab(tabs);

function isNotFound(error: unknown): boolean {
  return error instanceof ProblemDetailError && error.problem.status === HTTP_NOT_FOUND;
}

/** 404（删掉了、权限被收回）整页换成「不存在」；已显示着的工具再拉失败时只提示 */
function onLoadError(error: unknown): void {
  if (isNotFound(error)) {
    tool.value = undefined;
    notFound.value = true;
  } else if (tool.value) {
    showToolProblem(error);
  }
}

function reload(): Promise<void> {
  const id = toolId.value;
  return load.run(
    (signal) => getTool(id, signal),
    (next) => {
      tool.value = next;
      notFound.value = false;
    },
  );
}

function select(name: TabPaneName): void {
  active.value = tabs.value.find((tab) => tab === name);
}

// 离开详情页时 toolId 会变成空串，那时不再拉
watch(
  toolId,
  () => {
    if (route.name !== ROUTE_NAMES.toolDetail) {
      return;
    }
    tool.value = undefined;
    notFound.value = false;
    void reload();
  },
  { immediate: true },
);
</script>

<template>
  <div v-loading="!tool && load.loading" class="tool-detail">
    <template v-if="tool">
      <ToolHeader :tool="tool" @changed="reload" />
      <ElTabs v-if="active" :model-value="active" @update:model-value="select">
        <ElTabPane v-for="tab in tabs" :key="tab" :name="tab" :label="t(TAB_I18N[tab])" lazy>
          <PackageTab v-if="isPackageTab(tool, tab)" :tab="tab" :tool="tool" @changed="reload" />
          <OperationsTab v-else-if="tab === 'operations'" :tool="tool" @changed="reload" />
          <CodeTab v-else-if="tab === 'code'" :tool="tool" @changed="reload" />
          <VersionsTab v-else-if="tab === 'versions'" :tool="tool" @changed="reload" />
          <SettingsTab v-else-if="tab === 'settings'" :tool="tool" @changed="reload" />
          <ResourceGrantPanel
            v-else-if="tab === 'grants'"
            resource-type="tool"
            :resource-id="tool.id"
            :readonly="tool.status === 'revoked'"
          />
          <ReferencesTab v-else :tool="tool" />
        </ElTabPane>
      </ElTabs>
    </template>
    <template v-else-if="notFound || load.failed">
      <PageHeader :title="t('menus.toolList')" />
      <EmptyState v-if="notFound" :text="t('tools.detail.notFound')" />
      <EmptyState v-else :text="t('common.loadFailed')">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
    </template>
  </div>
</template>

<style scoped lang="scss">
.tool-detail {
  min-height: 240px;
}
</style>
