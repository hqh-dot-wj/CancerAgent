<script setup lang="ts">
import { ref, shallowRef, watch } from 'vue';
import { type AgentVersionOut, listAgentVersions } from '@/api/agents';
import { useCursorList } from '@/composables/useCursorList';
import type { Issue } from '@/workflow/dsl/types';
import type { AgentTabProps } from '../tabs';
import RollbackRejectedDialog from './RollbackRejectedDialog.vue';
import VersionTable from './VersionTable.vue';
import VersionViewer from './VersionViewer.vue';

/**
 * 版本页签（要 view）：版本表、回滚、覆盖草稿、查看（admin-agent-v1.md 第 6 节）。
 * 回滚、覆盖草稿成功后 emit('changed')，详情页重新拉智能体（读数跟着变）；
 * 智能体的当前版本变了（页头发布了新版本）而本页还没标出它时，重新拉本页。
 */
defineOptions({ name: 'AgentVersionsTab' });

const props = defineProps<AgentTabProps>();

const emit = defineEmits<{ changed: [] }>();

interface Rejection {
  version: AgentVersionOut;
  issues: readonly Issue[];
}

const list = useCursorList((cursor) => listAgentVersions(props.agent.id, cursor));
const viewing = ref(false);
const viewed = shallowRef<AgentVersionOut>();
const rejecting = ref(false);
const rejection = shallowRef<Rejection>();

watch(
  () => props.agent.current_version?.id,
  (id) => {
    if (id && !list.items.some((item) => item.id === id && item.is_current)) {
      void list.reload();
    }
  },
);

function view(version: AgentVersionOut): void {
  viewed.value = version;
  viewing.value = true;
}

/** 先拉本页再通知详情页：智能体拉回来时本页已标出新的当前版本，上面的 watch 不会再拉一次 */
async function onRolledBack(): Promise<void> {
  await list.reload();
  emit('changed');
}

function onRejected(version: AgentVersionOut, issues: readonly Issue[]): void {
  rejection.value = { version, issues };
  rejecting.value = true;
}
</script>

<template>
  <div class="agent-versions-tab">
    <VersionTable
      :agent="agent"
      :list="list"
      @view="view"
      @rolled-back="onRolledBack"
      @rejected="onRejected"
      @restored="emit('changed')"
    />
    <VersionViewer
      v-if="viewed"
      v-model="viewing"
      :agent="agent"
      :version="viewed"
      @restored="emit('changed')"
    />
    <RollbackRejectedDialog
      v-if="rejection"
      v-model="rejecting"
      :agent="agent"
      :version="rejection.version"
      :issues="rejection.issues"
      @restored="emit('changed')"
    />
  </div>
</template>
