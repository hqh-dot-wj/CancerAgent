<script setup lang="ts">
import type { RunState } from '@agent-platform/chat-ui';
import { computed, ref, watch } from 'vue';
import type { PendingItem } from '@/api/agentRuns';
import type { Graph } from '@/workflow/dsl/types';
import { useNodeName } from '../runText';
import type { PendingHost } from '../useRunStream';
import ConfirmationCard from './ConfirmationCard.vue';
import HumanInputCard from './HumanInputCard.vue';
import { usePendingActions } from './usePendingActions';

/**
 * 一次运行停下来等处理的项（admin-agent-v1.md 第 5.7 节）：几项同时停着时逐项列出、逐项处理。
 * 项来自事件归并出的 state.pending（刷新、重新订阅后由 host 按 GET /runs/{id} 同步）；
 * 409 以后改成「已处理」的项留在原位，直到换了一轮。
 */
const props = defineProps<{
  runId: string;
  state: RunState;
  host: PendingHost;
  /** 当前草稿：表单没有标题时写节点名 */
  graph: Graph | null;
}>();

interface Entry {
  readonly item: PendingItem;
  readonly closed: boolean;
}

const actions = usePendingActions(
  () => props.runId,
  () => props.host,
);
const nodeName = useNodeName(() => props.graph);
// 第一次出现的先后
const order = ref<readonly string[]>([]);

watch(
  () => props.state.pending,
  (pending) => {
    const known = new Set(order.value);
    const added = pending.map((item) => item.item_id).filter((id) => !known.has(id));
    if (added.length > 0) {
      order.value = [...order.value, ...added];
    }
  },
  { immediate: true },
);

const entries = computed<Entry[]>(() => {
  const live = new Map(props.state.pending.map((item) => [item.item_id, item]));
  return order.value.flatMap((id) => {
    const closed = actions.closed.get(id);
    const item = closed ?? live.get(id);
    return item ? [{ item, closed: closed !== undefined }] : [];
  });
});
</script>

<template>
  <div v-if="entries.length > 0" class="pending-list">
    <template v-for="{ item, closed } in entries" :key="item.item_id">
      <ConfirmationCard
        v-if="item.kind === 'tool_confirmation'"
        :item="item"
        :closed="closed"
        :busy="actions.busy === item.item_id"
        :locked="actions.busy !== null"
        @decide="(approved) => actions.confirm(item, approved)"
      />
      <HumanInputCard
        v-else
        :item="item"
        :node-name="nodeName(item.node_id, 'human_input')"
        :closed="closed"
        :busy="actions.busy === item.item_id"
        :locked="actions.busy !== null"
        :problem="actions.problems.get(item.item_id) ?? null"
        @submit="(actionId, values) => actions.respond(item, actionId, values)"
        @edit="actions.clearProblem(item.item_id)"
      />
    </template>
  </div>
</template>

<style scoped lang="scss">
.pending-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
</style>
