<script setup lang="ts">
import { ElButton, ElCollapse, ElCollapseItem, ElInput } from 'element-plus';
import { computed, nextTick, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { FieldDecl, Graph } from '@/workflow/dsl/types';
import ChatTurn from './ChatTurn.vue';
import InputFields from './InputFields.vue';
import { collectInputs } from './inputForm';
import PendingList from './pending/PendingList.vue';
import { useModeText } from './runText';
import type { DebugSession, DebugTurn } from './useDebugSession';
import { useInputValues } from './useInputValues';

/**
 * 对话型调试（admin-agent-v1.md 第 5.4 节）：消息列表；开始节点有声明的输入时，输入框上方是默认收起的
 * 「输入」区，每轮都带上；输入框回车发送、Shift+回车换行，运行中「发送」变成「停止」。
 * 从画布发起的单节点试跑、从这里运行也列在消息里，问题的位置写方式（第 5.6 节）。
 * 停下来等处理的确认卡片、人工输入表单接在最后一轮的回答后面（第 5.7 节）：只有它可能停着。
 */
const props = defineProps<{
  session: DebugSession;
  fields: readonly FieldDecl[];
  disabled: boolean;
  /** 当前草稿：方式里写节点名 */
  graph: Graph | null;
}>();

const emit = defineEmits<{ detail: [runId: string] }>();

const MAX_ROWS = 6;
const AUTOSIZE = { minRows: 2, maxRows: MAX_ROWS };
// 离底部不到这么远时，新内容到来跟着滚到底；往上翻看时不打扰
const STICK_PX = 48;

const { t } = useI18n();
const query = ref('');
const openInputs = ref<string[]>([]);
const listRef = ref<HTMLElement>();
const { values, setValue, formProblem } = useInputValues(() => props.fields, props.session);
const modeText = useModeText(() => props.graph);

const lastIndex = computed(() => props.session.turns.length - 1);
const canSend = computed(
  () => !props.disabled && !props.session.starting && query.value.trim() !== '',
);

function queryOf(turn: DebugTurn): string {
  return turn.request.mode === 'full' ? String(turn.request.inputs.query ?? '') : '';
}

function noteOf(turn: DebugTurn): string {
  return turn.request.mode === 'full' ? '' : modeText(turn.request.mode, turn.request.nodeId);
}

async function send(): Promise<void> {
  if (!canSend.value || props.session.running) {
    return;
  }
  const text = query.value.trim();
  const started = await props.session.start({
    ...collectInputs(props.fields, values.value),
    query: text,
  });
  if (started) {
    query.value = '';
  }
}

function onEnter(event: Event): void {
  const key = event as KeyboardEvent;
  if (key.shiftKey || key.isComposing) {
    return;
  }
  event.preventDefault();
  void send();
}

// 「输入」区默认收起：后端指出某个输入不对时展开，错误才看得见
watch(
  () => props.session.inputProblem?.field,
  (name) => {
    if (name && props.fields.some((item) => item.name === name)) {
      openInputs.value = ['inputs'];
    }
  },
);

watch(
  () => props.session.turns.at(-1)?.state,
  () => {
    const list = listRef.value;
    if (list && list.scrollHeight - list.scrollTop - list.clientHeight <= STICK_PX) {
      void nextTick(() => {
        list.scrollTop = list.scrollHeight;
      });
    }
  },
);
</script>

<template>
  <div class="chat-debug">
    <div ref="listRef" class="chat-debug__messages">
      <template v-for="(turn, index) in session.turns" :key="turn.key">
        <ChatTurn
          :query="queryOf(turn)"
          :note="noteOf(turn)"
          :state="turn.state"
          :can-retry="index === lastIndex && !session.running && !session.starting"
          :failure="index === lastIndex ? session.failure : ''"
          @retry="session.retry()"
          @reconnect="session.reconnect()"
          @detail="emit('detail', turn.runId)"
        />
        <PendingList
          v-if="index === lastIndex"
          :run-id="turn.runId"
          :state="turn.state"
          :host="session"
          :graph="graph"
        />
      </template>
    </div>
    <ElCollapse v-if="fields.length > 0" v-model="openInputs" class="chat-debug__inputs">
      <ElCollapseItem :title="t('agentRuns.debug.inputs')" name="inputs">
        <InputFields
          :values="values"
          :fields="fields"
          :problem="session.inputProblem"
          :disabled="disabled"
          @update="setValue"
        />
      </ElCollapseItem>
    </ElCollapse>
    <div class="chat-debug__composer">
      <ElInput
        v-model="query"
        type="textarea"
        name="query"
        resize="none"
        :autosize="AUTOSIZE"
        :placeholder="t('agentRuns.debug.query')"
        :aria-label="t('agentRuns.debug.query')"
        :disabled="disabled"
        @keydown.enter="onEnter"
      />
      <div class="chat-debug__actions">
        <span v-if="formProblem" class="chat-debug__problem">{{ formProblem }}</span>
        <ElButton v-if="session.running" :loading="session.stopping" @click="session.stop()">
          {{ t('agentRuns.debug.stop') }}
        </ElButton>
        <ElButton
          v-else
          type="primary"
          :loading="session.starting"
          :disabled="!canSend"
          @click="send"
        >
          {{ t('agentRuns.debug.send') }}
        </ElButton>
      </div>
    </div>
  </div>
</template>

<style scoped lang="scss">
.chat-debug {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;

  &__messages {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 20px;
    min-height: 0;
    padding: 16px;
    overflow-y: auto;
  }

  &__inputs {
    max-height: 40%;
    padding: 0 16px;
    overflow-y: auto;
    border-top: 1px solid var(--ap-border-color);
  }

  &__composer {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 12px 16px;
    border-top: 1px solid var(--ap-border-color);
  }

  &__actions {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: flex-end;
  }

  &__problem {
    flex: 1;
    font-size: 12px;
    color: var(--el-color-danger);
  }
}
</style>
