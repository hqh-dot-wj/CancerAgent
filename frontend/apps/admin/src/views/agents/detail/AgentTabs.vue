<script setup lang="ts">
import { ElTabPane, ElTabs, type TabPaneName } from 'element-plus';
import { type Component, computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AgentOut } from '@/api/agents';
import ResourceGrantPanel from '@/components/grant/ResourceGrantPanel.vue';
import type { Issue } from '@/workflow/dsl/types';
import BuildTab from '../build/BuildTab.vue';
import SettingsTab from '../settings/SettingsTab.vue';
import { type AgentTab, provideActiveTab, TAB_I18N, useTabQuery, visibleTabs } from '../tabs';
import VersionsTab from '../versions/VersionsTab.vue';

/**
 * 详情页的页签（admin-agent-v1.md 第 1.2、1.4 节）：按 my_actions 只列能看到的；第一次打开才挂载，
 * 切走不卸载（lazy）。当前页签与 ?tab= 同步，并提供给各页签（useTabActive）。
 * 编辑器要定位某个问题（问题列表、发布弹窗里点了一行）时切到编排页签，定位到字段由编排页签自己做。
 */
defineOptions({ name: 'AgentTabs' });

const props = defineProps<{
  agent: AgentOut;
  /** 编辑器的 focusRequest */
  focusRequest: Issue | null;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const TAB_COMPONENTS: Readonly<Partial<Record<AgentTab, Component>>> = {
  build: BuildTab,
  versions: VersionsTab,
  settings: SettingsTab,
};

const { t } = useI18n();
const tabs = computed(() => visibleTabs(props.agent));
const active = useTabQuery(tabs);
provideActiveTab(active);

watch(
  () => props.focusRequest,
  (issue) => {
    if (issue && tabs.value.includes('build')) {
      active.value = 'build';
    }
  },
);

function select(name: TabPaneName): void {
  active.value = tabs.value.find((tab) => tab === name);
}
</script>

<template>
  <ElTabs v-if="active" :model-value="active" class="agent-tabs" @update:model-value="select">
    <ElTabPane v-for="tab in tabs" :key="tab" :name="tab" :label="t(TAB_I18N[tab])" lazy>
      <ResourceGrantPanel v-if="tab === 'grants'" resource-type="agent" :resource-id="agent.id" />
      <component :is="TAB_COMPONENTS[tab]" v-else :agent="agent" @changed="emit('changed')" />
    </ElTabPane>
  </ElTabs>
</template>

<style scoped lang="scss">
.agent-tabs {
  flex: 1;
  min-height: 0;

  // 主区不滚动（meta.fullHeight）：页签内容在自己的区域里滚，编排页签用满这块高度。
  // 只管自己这一层的页签，页签内容里再用 ElTabs 时不受影响
  > :deep(.el-tabs__content > .el-tab-pane) {
    height: 100%;
    overflow: auto;
  }
}
</style>
