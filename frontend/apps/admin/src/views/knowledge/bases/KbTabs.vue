<script setup lang="ts">
import { ElTabPane, ElTabs, type TabPaneName } from 'element-plus';
import { type Component, computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import ResourceGrantPanel from '@/components/grant/ResourceGrantPanel.vue';
import DocumentsTab from '../documents/DocumentsTab.vue';
import EvalTab from '../eval/EvalTab.vue';
import HitTestTab from '../retrieval/HitTestTab.vue';
import SettingsTab from '../settings/SettingsTab.vue';
import SpacesTab from '../spaces/SpacesTab.vue';
import { provideActiveTab, TAB_I18N, type KnowledgeTab, visibleTabs } from '../tabs';
import TermsTab from '../terms/TermsTab.vue';
import { useTabQuery } from './useTabQuery';

/**
 * 详情页的页签：按 my_actions 只列能看到的；第一次打开才挂载，切走不卸载（lazy）。
 * 当前页签与 ?tab= 同步，并提供给各页签（useTabActive）；页签改了知识库时向上抛 changed。
 */
defineOptions({ name: 'KbTabs' });

const props = defineProps<{
  kb: KnowledgeBaseOut;
}>();

const emit = defineEmits<{
  changed: [];
}>();

/** 内容页签的组件（契约见 ../tabs.ts）；授权页签单独接 ResourceGrantPanel */
const TAB_COMPONENTS: Readonly<Partial<Record<KnowledgeTab, Component>>> = {
  documents: DocumentsTab,
  'hit-test': HitTestTab,
  eval: EvalTab,
  terms: TermsTab,
  settings: SettingsTab,
  spaces: SpacesTab,
};

const { t } = useI18n();
const tabs = computed(() => visibleTabs(props.kb));
const active = useTabQuery(tabs);
provideActiveTab(active);

function select(name: TabPaneName): void {
  active.value = tabs.value.find((tab) => tab === name);
}
</script>

<template>
  <ElTabs v-if="active" :model-value="active" class="kb-tabs" @update:model-value="select">
    <ElTabPane v-for="tab in tabs" :key="tab" :name="tab" :label="t(TAB_I18N[tab])" lazy>
      <ResourceGrantPanel
        v-if="tab === 'grants'"
        resource-type="knowledge_base"
        :resource-id="kb.id"
      />
      <component :is="TAB_COMPONENTS[tab]" v-else :kb="kb" @changed="emit('changed')" />
    </ElTabPane>
  </ElTabs>
</template>
