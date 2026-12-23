<script setup lang="ts">
import type { RunState } from '@agent-platform/chat-ui';
import { ArrowLeft } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AgentKind } from '@/api/agents';
import { type DebugRunListItem, getRun, type RunOut } from '@/api/agentRuns';
import { useLatestLoad } from '@/composables/useLatestLoad';
import type { Graph } from '@/workflow/dsl/types';
import ChatTurn from './ChatTurn.vue';
import PendingList from './pending/PendingList.vue';
import { useModeText } from './runText';
import TaskResult from './TaskResult.vue';
import { useRunStream } from './useRunStream';

/**
 * 历史里的一次运行（admin-agent-v1.md 第 5.8 节）：重新订阅它的事件流，显示那次的回答或输出；
 * 还在跑的接着流，流已过期时后端补一条合成的终止事件。对话型的问题从 GET /runs/{id} 的 inputs 取。
 * 事件流归并出的状态交给调试面板（state），画布据此和步骤一起画节点状态。
 * 暂停的运行按 GET /runs/{id} 的 pending 画确认卡片、人工输入表单（第 5.7 节）：事件流从头重放，
 * 已经处理过的项会再出现一遍，以接口为准去掉。
 */
const props = defineProps<{
  item: DebugRunListItem;
  kind: AgentKind;
  /** 当前草稿：方式里写节点名 */
  graph: Graph | null;
}>();

const emit = defineEmits<{
  back: [];
  detail: [];
  state: [state: RunState | null];
}>();

const { t } = useI18n();
const stream = useRunStream();
const run = shallowRef<RunOut | null>(null);
// 问题拉不到时只是不显示，回答照样从事件流来
const load = useLatestLoad();
const modeText = useModeText(() => props.graph);
const note = computed(() =>
  props.item.mode === 'full' ? '' : modeText(props.item.mode, props.item.node_id),
);

// 流断了以后重新订阅：重放完以接口的 pending 为准
function reconnect(): void {
  stream.open(props.item.id);
  void stream.syncPending();
}

watch(
  () => props.item.id,
  (id) => {
    stream.open(id);
    void load.run(
      (signal) => getRun(id, signal),
      (result) => {
        run.value = result;
        stream.replacePending(result.pending);
      },
    );
  },
  { immediate: true },
);

watch(
  () => stream.state,
  (state) => emit('state', state),
  { immediate: true },
);
</script>

<template>
  <div class="history-run">
    <ElButton class="history-run__back" link :icon="ArrowLeft" @click="emit('back')">
      {{ t('agentRuns.history.back') }}
    </ElButton>
    <template v-if="stream.state && kind === 'chat'">
      <ChatTurn
        :query="String(run?.inputs.query ?? '')"
        :note="note"
        :state="stream.state"
        :failure="stream.failure"
        :started-at="run?.started_at ?? null"
        @reconnect="reconnect"
        @detail="emit('detail')"
      />
      <PendingList
        :key="item.id"
        :run-id="item.id"
        :state="stream.state"
        :host="stream"
        :graph="graph"
      />
    </template>
    <template v-else-if="stream.state">
      <PendingList
        :key="item.id"
        :run-id="item.id"
        :state="stream.state"
        :host="stream"
        :graph="graph"
      />
      <TaskResult
        :run-id="item.id"
        :note="note"
        :state="stream.state"
        :failure="stream.failure"
        :started-at="run?.started_at ?? null"
        @reconnect="reconnect"
        @detail="emit('detail')"
      />
    </template>
  </div>
</template>

<style scoped lang="scss">
.history-run {
  display: flex;
  flex-direction: column;
  gap: 16px;

  &__back {
    align-self: flex-start;
  }
}
</style>
