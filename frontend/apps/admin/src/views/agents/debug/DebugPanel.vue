<script setup lang="ts">
import { Clock, RefreshLeft } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AgentOut } from '@/api/agents';
import { useDraftEditorContext } from '@/workflow/editor/context';
import { agentAllows } from '../tabs';
import ChatDebug from './ChatDebug.vue';
import { startFields } from './inputForm';
import RunDetailDrawer from './RunDetailDrawer.vue';
import RunHistory from './RunHistory.vue';
import TaskDebug from './TaskDebug.vue';
import { useDebugSession } from './useDebugSession';

/**
 * 调试面板（admin-agent-v1.md 第 5 节）：编排页签右侧，要 edit。对话型、任务型各一种界面，加「历史」。
 * 顶部只有「新会话」（对话型）和「历史」切换，不加标题（第 9 节）。
 * 草稿从注入的编辑器取（useDraftEditorContext）：开始节点的输入字段来自 editor.graph，发起运行前 flush。
 * 编排页签第一次打开时挂载，之后收起只是隐藏；切到历史时对话也只是隐藏，会话不丢。
 */
defineOptions({ name: 'DebugPanel' });

const props = defineProps<{ agent: AgentOut }>();

const { t } = useI18n();
const editor = useDraftEditorContext();
// 详情页按智能体 id 重新挂载，这里不用跟着 id 变
const session = useDebugSession(props.agent.id, editor);
const editable = computed(() => agentAllows(props.agent, 'edit'));
const fields = computed(() => startFields(editor.graph.value));
const disabled = computed(() => !editor.graph.value || !editor.meta.value || editor.readonly.value);
const canReset = computed(() => session.turns.length > 0 && !session.running && !session.starting);
const showHistory = ref(false);
const detailRunId = ref<string | null>(null);
const detailOpen = ref(false);

function openDetail(runId: string): void {
  detailRunId.value = runId;
  detailOpen.value = true;
}
</script>

<template>
  <div v-if="editable" class="debug-panel">
    <div class="debug-panel__bar">
      <ElButton
        v-if="agent.kind === 'chat' && !showHistory"
        text
        :icon="RefreshLeft"
        :disabled="!canReset"
        @click="session.reset()"
      >
        {{ t('agentRuns.debug.newSession') }}
      </ElButton>
      <ElButton
        class="debug-panel__history"
        text
        :icon="Clock"
        :type="showHistory ? 'primary' : 'default'"
        :aria-pressed="showHistory"
        @click="showHistory = !showHistory"
      >
        {{ t('agentRuns.debug.history') }}
      </ElButton>
    </div>
    <div v-show="!showHistory" class="debug-panel__body">
      <ChatDebug
        v-if="agent.kind === 'chat'"
        :session="session"
        :fields="fields"
        :disabled="disabled"
        @detail="openDetail"
      />
      <TaskDebug
        v-else
        :session="session"
        :fields="fields"
        :disabled="disabled"
        @detail="openDetail"
      />
    </div>
    <RunHistory
      v-if="showHistory"
      class="debug-panel__body"
      :agent="agent"
      :graph="editor.graph.value"
      @detail="openDetail"
    />
    <RunDetailDrawer
      v-if="detailRunId"
      v-model="detailOpen"
      :run-id="detailRunId"
      :graph="editor.graph.value"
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

  &__history {
    margin-left: auto;
  }

  &__body {
    flex: 1;
    min-height: 0;
  }
}
</style>
