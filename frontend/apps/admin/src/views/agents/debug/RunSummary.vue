<script setup lang="ts">
import type { RunState } from '@agent-platform/chat-ui';
import { ElButton } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useInterval } from '@/composables/useInterval';
import RunReadouts from './RunReadouts.vue';
import RunStatusTag from './RunStatusTag.vue';
import { isTerminalStatus } from './runFormat';
import { useRunText } from './runText';

/**
 * 一次运行的结尾（admin-agent-v1.md 第 5.3 节）：状态；运行中计时，结束后是读数；
 * 失败时是错误文案，可以重试时附「重试」（用同样的输入再发一次）；「详情」打开运行详情。
 * 事件流断开时写明，附「重新连接」。
 */
const props = withDefaults(
  defineProps<{
    state: RunState;
    /** 只有最后一轮、没在跑的时候能重试 */
    canRetry?: boolean;
    /** 事件流断开的说明 */
    failure?: string;
    /** 重新订阅还在跑的运行时，接口给的开始时间 */
    startedAt?: string | null;
  }>(),
  { canRetry: false, failure: '', startedAt: null },
);

const emit = defineEmits<{
  retry: [];
  reconnect: [];
  detail: [];
}>();

// 计时显示到 0.1 秒
const TICK_MS = 100;

const { t } = useI18n();
const text = useRunText();
const since = ref<number | null>(null);
const now = ref(Date.now());

const terminal = computed(() => isTerminalStatus(props.state.status));
const errorText = computed(() => text.errorText(props.state.error));
const retryable = computed(() => props.canRetry && props.state.error?.retryable === true);
const clock = computed(() =>
  terminal.value || since.value === null ? '' : text.duration(Math.max(0, now.value - since.value)),
);

// 收到 run.start 开始计时
watch(
  () => props.state.status,
  (status) => {
    if (status === 'running' && since.value === null) {
      now.value = Date.now();
      since.value = props.startedAt ? Date.parse(props.startedAt) : now.value;
    }
  },
  { immediate: true },
);

useInterval(
  () => {
    now.value = Date.now();
  },
  TICK_MS,
  { active: () => clock.value !== '' },
);
</script>

<template>
  <div class="run-summary">
    <RunStatusTag :status="state.status" />
    <span v-if="clock" class="run-summary__clock">
      {{ t('agentRuns.readouts.elapsed', { value: clock }) }}
    </span>
    <RunReadouts v-if="terminal" :elapsed-ms="state.elapsedMs" :usage="state.usage" />
    <span v-if="errorText" class="run-summary__error">{{ errorText }}</span>
    <ElButton v-if="retryable" link type="primary" @click="emit('retry')">
      {{ t('agentRuns.debug.retry') }}
    </ElButton>
    <template v-if="failure">
      <span class="run-summary__error">{{ failure }}</span>
      <ElButton link type="primary" @click="emit('reconnect')">
        {{ t('agentRuns.debug.reconnect') }}
      </ElButton>
    </template>
    <ElButton v-if="terminal" link type="primary" @click="emit('detail')">
      {{ t('agentRuns.debug.detail') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.run-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  align-items: center;
  font-size: 12px;

  &__clock {
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }

  &__error {
    color: var(--el-color-danger);
  }

  :deep(.el-button.is-link) {
    font-size: 12px;
  }
}
</style>
