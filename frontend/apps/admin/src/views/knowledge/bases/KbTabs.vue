<script setup lang="ts">
import { ElTabPane, ElTabs, type TabPaneName } from 'element-plus';
import { type Component, computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute } from 'vue-router';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import ResourceGrantPanel from '@/components/grant/ResourceGrantPanel.vue';
import DocumentsTab from '../documents/DocumentsTab.vue';
import EvalTab from '../eval/EvalTab.vue';
import HitTestTab from '../retrieval/HitTestTab.vue';
import SettingsTab from '../settings/SettingsTab.vue';
import SpacesTab from '../spaces/SpacesTab.vue';
import {
  type KnowledgeTab,
  provideActiveTab,
  provideDiagnoseBridge,
  TAB_I18N,
  visibleTabs,
} from '../tabs';
import TermsTab from '../terms/TermsTab.vue';
import { useTabQuery } from './useTabQuery';

/**
 * 详情页的页签：按 my_actions 只列能看到的；第一次打开才挂载，切走不卸载（lazy）。
 * 当前页签与 ?tab= 同步，并提供给各页签（useTabActive）与跨页签逆向诊断桥（provideDiagnoseBridge）。
 * 知识库删除中时授权页签只读。
 */
defineOptions({ name: 'KbTabs' });

const props = defineProps<{
  kb: KnowledgeBaseOut;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const TAB_COMPONENTS: Readonly<Partial<Record<KnowledgeTab, Component>>> = {
  documents: DocumentsTab,
  'hit-test': HitTestTab,
  eval: EvalTab,
  terms: TermsTab,
  settings: SettingsTab,
  spaces: SpacesTab,
};

const { t } = useI18n();
const route = useRoute();
const tabs = computed(() => visibleTabs(props.kb));
const active = useTabQuery(tabs);
provideActiveTab(active);

const initialQuery = typeof route.query.q === 'string' ? route.query.q.trim() || null : null;
const pendingQuery = ref<string | null>(initialQuery);

provideDiagnoseBridge({
  pendingQuery,
  diagnose(query: string) {
    pendingQuery.value = query;
    if (tabs.value.includes('hit-test')) {
      active.value = 'hit-test';
    }
  },
});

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
        :readonly="kb.status === 'deleting'"
      />
      <component :is="TAB_COMPONENTS[tab]" v-else :kb="kb" @changed="emit('changed')" />
    </ElTabPane>
  </ElTabs>
</template>
