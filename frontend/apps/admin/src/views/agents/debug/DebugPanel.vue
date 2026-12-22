<script setup lang="ts">
import { Clock, RefreshLeft, Tickets } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AgentOut } from '@/api/agents';
import { useDraftEditorContext } from '@/workflow/editor/context';
import { agentAllows } from '../tabs';
import { type HistoryView, historySource, turnSource } from './canvasView';
import ChatDebug from './ChatDebug.vue';
import { startFields } from './inputForm';
import RunDetailDrawer from './RunDetailDrawer.vue';
import RunHistory from './RunHistory.vue';
import SingleNodeDialog from './SingleNodeDialog.vue';
import TaskDebug from './TaskDebug.vue';
import { useCanvasActions } from './useCanvasActions';
import { useCanvasView } from './useCanvasView';
import { useDebugSession } from './useDebugSession';
import VariablesPanel from './VariablesPanel.vue';

/**
 * 调试面板（admin-agent-v1.md 第 5 节）：编排页签右侧，要 edit。对话型、任务型各一种界面，加「变量」「历史」。
 * 顶部只有「新会话」（对话型）和两个切换，不加标题（第 9 节）。变量是会话里最近一次运行的变量池。
 * 草稿从注入的编辑器取（useDraftEditorContext）：开始节点的输入字段来自 editor.graph，发起运行前 flush。
 * 和画布经桥联动（第 15 节）：挂载时登记「试跑」「从这里运行」，没挂载时画布上这两个点不了，所以编排页签
 * 有 edit 时就要挂上它（收起只是隐藏）；画布显示最近一次运行的节点状态，历史里点开一次时换成那一次。
 * 切到变量、历史时对话也只是隐藏，会话不丢。
 */
defineOptions({ name: 'DebugPanel' });

const props = defineProps<{ agent: AgentOut }>();

type PanelView = 'main' | 'variables' | 'history';

const { t } = useI18n();
const editor = useDraftEditorContext();
// 详情页按智能体 id 重新挂载，这里不用跟着 id 变
const session = useDebugSession(props.agent.id, editor);
const editable = computed(() => agentAllows(props.agent, 'edit'));
const fields = computed(() => startFields(editor.graph.value));
const disabled = computed(() => !editor.graph.value || !editor.meta.value || editor.readonly.value);
const canReset = computed(() => session.turns.length > 0 && !session.running && !session.starting);
const panel = ref<PanelView>('main');
const historyView = shallowRef<HistoryView | null>(null);
const lastTurn = computed(() => session.turns.at(-1) ?? null);
const detailRunId = ref<string | null>(null);
const detailOpen = ref(false);

const { testing, closeTest } = useCanvasActions({
  session,
  editor,
  ready: computed(() => editable.value && !disabled.value),
  onLaunched: () => {
    panel.value = 'main';
  },
});

useCanvasView(
  () =>
    panel.value === 'history' && historyView.value
      ? historySource(historyView.value)
      : turnSource(lastTurn.value),
  () => editor.graph.value,
);

// 离开历史时画布换回最近一次运行
watch(panel, (value) => {
  if (value !== 'history') {
    historyView.value = null;
  }
});

function toggle(next: PanelView): void {
  panel.value = panel.value === next ? 'main' : next;
}

function openDetail(runId: string): void {
  detailRunId.value = runId;
  detailOpen.value = true;
}
</script>

<template>
  <div v-if="editable" class="debug-panel">
    <div class="debug-panel__bar">
      <ElButton
        v-if="agent.kind === 'chat' && panel === 'main'"
        text
        :icon="RefreshLeft"
        :disabled="!canReset"
        @click="session.reset()"
      >
        {{ t('agentRuns.debug.newSession') }}
      </ElButton>
      <ElButton
        class="debug-panel__toggles"
        text
        :icon="Tickets"
        :type="panel === 'variables' ? 'primary' : 'default'"
        :aria-pressed="panel === 'variables'"
        @click="toggle('variables')"
      >
        {{ t('agentRuns.debug.variables') }}
      </ElButton>
      <ElButton
        text
        :icon="Clock"
        :type="panel === 'history' ? 'primary' : 'default'"
        :aria-pressed="panel === 'history'"
        @click="toggle('history')"
      >
        {{ t('agentRuns.debug.history') }}
      </ElButton>
    </div>
    <div v-show="panel === 'main'" class="debug-panel__body">
      <ChatDebug
        v-if="agent.kind === 'chat'"
        :session="session"
        :fields="fields"
        :disabled="disabled"
        :graph="editor.graph.value"
        @detail="openDetail"
      />
      <TaskDebug
        v-else
        :session="session"
        :fields="fields"
        :disabled="disabled"
        :graph="editor.graph.value"
        @detail="openDetail"
      />
    </div>
    <VariablesPanel
      v-if="panel === 'variables'"
      class="debug-panel__body"
      :run-id="lastTurn?.runId ?? null"
      :status="lastTurn?.state.status ?? null"
      :graph="editor.graph.value"
    />
    <RunHistory
      v-if="panel === 'history'"
      class="debug-panel__body"
      :agent="agent"
      :graph="editor.graph.value"
      @detail="openDetail"
      @view="historyView = $event"
    />
    <RunDetailDrawer
      v-if="detailRunId"
      v-model="detailOpen"
      :run-id="detailRunId"
      :graph="editor.graph.value"
    />
    <SingleNodeDialog
      v-if="testing"
      :key="testing.key"
      :agent-id="agent.id"
      :node-id="testing.nodeId"
      :prefill-run-id="session.lastEnded?.runId ?? null"
      :graph="editor.graph.value"
      :session="session"
      @started="panel = 'main'"
      @closed="closeTest"
    />
  </div>
</template>

<style scoped lang="scss">
.debug-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: var(--ap-bg-surface);

  &__bar {
    display: flex;
    flex: none;
    gap: 4px;
    align-items: center;
    padding: 8px 12px;
    border-bottom: 1px solid var(--ap-border-color);
  }

  // 「变量」「历史」靠右
  &__toggles {
    margin-left: auto;
  }

  &__body {
    flex: 1;
    min-height: 0;
  }
}
</style>
