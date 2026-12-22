<script setup lang="ts">
// 节点在这里登记：详情页在异步分包里，节点和 CodeMirror 不进首屏
import '@/workflow/nodes';
import { computed, ref, watch } from 'vue';
import type { AgentOut } from '@/api/agents';
import ConflictDialog from '@/workflow/editor/ConflictDialog.vue';
import { useDraftEditor } from '@/workflow/editor/useDraftEditor';
import { provideAgentTools } from '../bindings/useAgentTools';
import { agentAllows } from '../tabs';
import AgentHeader from './AgentHeader.vue';
import AgentTabs from './AgentTabs.vue';

/**
 * 一个智能体的详情：页头、读数、页签，以及它们共用的草稿编辑器。详情页按 agent.id 加 :key，
 * 换智能体时整个重新挂载，编辑器不跨智能体复用。
 * - 编辑器在这里创建并 provide 给页签和弹窗；没有 view（只有 manage_any）时不拉草稿，也不挂冲突弹窗；
 * - 工具绑定和 HTTP 凭据也在这里 provide 一份，简单模式、画布、节点面板和弹窗共用；
 * - 「有未发布的修改」谁新用谁：智能体（重新拉）和编辑器（每次加载、保存成功，meta 换成新对象）各报一次；
 * - 改了智能体（设置、发布、回滚）时 emit('changed')，详情页重新拉。
 */
defineOptions({ name: 'AgentWorkspace' });

const props = defineProps<{
  agent: AgentOut;
}>();

const emit = defineEmits<{
  changed: [];
  deleted: [];
}>();

const canView = computed(() => agentAllows(props.agent, 'view'));
const canEdit = computed(() => agentAllows(props.agent, 'edit'));
// 只取一次 id：换智能体时详情页会重新挂载这个组件
const editor = useDraftEditor(props.agent.id, { canView, canEdit });
provideAgentTools(props.agent.id, { canView, canEdit });
const { focusRequest, meta } = editor;
const unpublished = ref(props.agent.has_unpublished_changes);

watch(
  () => props.agent,
  (agent) => {
    // 重新拉智能体和自动保存同时进行时，拉回来的可能是保存前的草稿：比编辑器手里的旧就不用
    const saved = meta.value;
    if (!saved || saved.revision <= agent.draft_revision) {
      unpublished.value = agent.has_unpublished_changes;
    }
  },
);

watch(meta, (next) => {
  if (next) {
    unpublished.value = next.hasUnpublishedChanges;
  }
});
</script>

<template>
  <div class="agent-workspace">
    <AgentHeader
      :agent="agent"
      :unpublished="unpublished"
      @published="emit('changed')"
      @deleted="emit('deleted')"
    />
    <AgentTabs :agent="agent" :focus-request="focusRequest" @changed="emit('changed')" />
    <ConflictDialog v-if="canView" />
  </div>
</template>

<style scoped lang="scss">
.agent-workspace {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}
</style>
