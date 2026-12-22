<script setup lang="ts">
import { ElButton, ElDialog } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type AgentOut, type AgentVersionOut, getAgentVersion } from '@/api/agents';
import { useLatestLoad } from '@/composables/useLatestLoad';
import type { Graph, Issue } from '@/workflow/dsl/types';
import IssueList from '@/workflow/editor/IssueList.vue';
import { agentAllows } from '../tabs';
import RestoreDraftAction from './RestoreDraftAction.vue';

/**
 * 回滚被拒（400 GRAPH_INVALID，agent-v1.md 12.4）：列出问题。问题指向这个版本的图，不是草稿，
 * 所以节点名从这个版本取，点了也不定位。有 edit 时附「覆盖草稿」：先把这个版本放进草稿，修好再发布。
 */
defineOptions({ name: 'RollbackRejectedDialog' });

const props = defineProps<{
  agent: AgentOut;
  version: AgentVersionOut;
  issues: readonly Issue[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{ restored: [] }>();

const { t } = useI18n();
const graph = shallowRef<Graph | null>(null);
const load = useLatestLoad();
const canRestore = computed(() => agentAllows(props.agent, 'edit'));

// 只为显示节点名：取不到时问题列表显示节点 id
watch(
  () => [visible.value, props.version.id] as const,
  ([open, versionId]) => {
    if (!open) {
      return;
    }
    graph.value = null;
    void load.run(
      (signal) => getAgentVersion(props.agent.id, versionId, signal),
      (detail) => {
        graph.value = detail.graph;
      },
    );
  },
  { immediate: true },
);

function onRestored(): void {
  visible.value = false;
  emit('restored');
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('agentVersions.rejected.title', { version: version.version })"
    width="560px"
    append-to-body
  >
    <IssueList :issues="issues" :graph="graph" />
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.close') }}</ElButton>
      <RestoreDraftAction
        v-if="canRestore"
        :agent-id="agent.id"
        :version="version"
        @restored="onRestored"
      />
    </template>
  </ElDialog>
</template>
