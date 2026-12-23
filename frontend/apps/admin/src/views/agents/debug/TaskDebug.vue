<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { FieldDecl, Graph } from '@/workflow/dsl/types';
import InputFields from './InputFields.vue';
import { collectInputs } from './inputForm';
import PendingList from './pending/PendingList.vue';
import { useModeText } from './runText';
import TaskResult from './TaskResult.vue';
import type { DebugSession } from './useDebugSession';
import { useInputValues } from './useInputValues';

/**
 * 任务型调试（admin-agent-v1.md 第 5.4 节）：按开始节点的输入生成表单，「运行」，运行中变成「停止」；
 * 下面是最近一次运行的结果，从画布发起的（单节点试跑、从这里运行）在开头写方式。
 * 停下来等处理的确认卡片、人工输入表单在结果区上方（第 5.7 节）。
 */
const props = defineProps<{
  session: DebugSession;
  fields: readonly FieldDecl[];
  disabled: boolean;
  /** 当前草稿：方式里写节点名 */
  graph: Graph | null;
}>();

const emit = defineEmits<{ detail: [runId: string] }>();

const { t } = useI18n();
const { values, setValue, formProblem } = useInputValues(() => props.fields, props.session);
const modeText = useModeText(() => props.graph);
const last = computed(() => props.session.turns.at(-1) ?? null);
const note = computed(() => {
  const request = last.value?.request;
  return request && request.mode !== 'full' ? modeText(request.mode, request.nodeId) : '';
});
const idle = computed(() => !props.session.running && !props.session.starting);

function run(): void {
  void props.session.start(collectInputs(props.fields, values.value));
}

function openDetail(): void {
  if (last.value) {
    emit('detail', last.value.runId);
  }
}
</script>

<template>
  <div class="task-debug">
    <InputFields
      v-if="fields.length > 0"
      :values="values"
      :fields="fields"
      :problem="session.inputProblem"
      :disabled="disabled"
      @update="setValue"
    />
    <div class="task-debug__actions">
      <span v-if="formProblem" class="task-debug__problem">{{ formProblem }}</span>
      <ElButton v-if="session.running" :loading="session.stopping" @click="session.stop()">
        {{ t('agentRuns.debug.stop') }}
      </ElButton>
      <ElButton v-else type="primary" :loading="session.starting" :disabled="disabled" @click="run">
        {{ t('agentRuns.debug.run') }}
      </ElButton>
    </div>
    <PendingList
      v-if="last"
      :key="`pending-${last.key}`"
      :run-id="last.runId"
      :state="last.state"
      :host="session"
      :graph="graph"
    />
    <TaskResult
      v-if="last"
      :key="last.key"
      class="task-debug__result"
      :run-id="last.runId"
      :note="note"
      :state="last.state"
      :can-retry="idle"
      :failure="session.failure"
      @retry="session.retry()"
      @reconnect="session.reconnect()"
      @detail="openDetail"
    />
  </div>
</template>

<style scoped lang="scss">
.task-debug {
  display: flex;
  flex-direction: column;
  gap: 16px;
  height: 100%;
  min-height: 0;
  padding: 16px;
  overflow-y: auto;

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

  &__result {
    padding-top: 16px;
    border-top: 1px solid var(--ap-border-color);
  }
}
</style>
