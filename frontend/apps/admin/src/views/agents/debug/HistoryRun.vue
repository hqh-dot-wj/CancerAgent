<script setup lang="ts">
import { ArrowLeft } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AgentKind } from '@/api/agents';
import { type DebugRunListItem, getRun, type RunOut } from '@/api/agentRuns';
import { useLatestLoad } from '@/composables/useLatestLoad';
import ChatTurn from './ChatTurn.vue';
import TaskResult from './TaskResult.vue';
import { useRunStream } from './useRunStream';

/**
 * 历史里的一次运行（admin-agent-v1.md 第 5.8 节）：重新订阅它的事件流，显示那次的回答或输出；
 * 还在跑的接着流，流已过期时后端补一条合成的终止事件。对话型的问题从 GET /runs/{id} 的 inputs 取。
 */
const props = defineProps<{
  item: DebugRunListItem;
  kind: AgentKind;
}>();

const emit = defineEmits<{
  back: [];
  detail: [];
}>();

const { t } = useI18n();
const stream = useRunStream();
const run = shallowRef<RunOut | null>(null);
// 问题拉不到时只是不显示，回答照样从事件流来
const load = useLatestLoad();

function subscribe(): void {
  stream.open(props.item.id);
}

watch(
  () => props.item.id,
  (id) => {
    subscribe();
    void load.run(
      (signal) => getRun(id, signal),
      (result) => {
        run.value = result;
      },
    );
  },
  { immediate: true },
);
</script>

<template>
  <div class="history-run">
    <ElButton class="history-run__back" link :icon="ArrowLeft" @click="emit('back')">
      {{ t('agentRuns.history.back') }}
    </ElButton>
    <template v-if="stream.state">
      <ChatTurn
        v-if="kind === 'chat'"
        :query="String(run?.inputs.query ?? '')"
        :state="stream.state"
        :failure="stream.failure"
        :started-at="run?.started_at ?? null"
        @reconnect="subscribe"
        @detail="emit('detail')"
      />
      <TaskResult
        v-else
        :state="stream.state"
        :failure="stream.failure"
        :started-at="run?.started_at ?? null"
        @reconnect="subscribe"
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
