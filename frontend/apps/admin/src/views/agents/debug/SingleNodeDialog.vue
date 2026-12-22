<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { ElButton, ElDialog, ElForm, ElFormItem, ElMessage, vLoading } from 'element-plus';
import { computed, onMounted, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { getNodeRefs, type NodeRefsOut } from '@/api/agents';
import { getRunVariables, type RunVariablesOut } from '@/api/agentRuns';
import { showProblem } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { useNodeNames, varTypeLabelKey } from '@/workflow/controls/labels';
import type { Graph } from '@/workflow/dsl/types';
import { useDraftEditorContext } from '@/workflow/editor/context';
import { inputProblemOf, reportRunError } from './debugLaunch';
import RefFieldInput from './RefFieldInput.vue';
import { useNodeName } from './runText';
import {
  collectNodeInputs,
  jsonInvalid,
  prefillValues,
  type RefField,
  refFields,
  type RefValues,
} from './singleNodeForm';
import type { DebugSession } from './useDebugSession';

/**
 * 单节点试跑（admin-agent-v1.md 第 5.6 节）：打开时先 flush（没存上就提示并关掉），再按
 * GET /agents/{id}/draft/nodes/{node_id}/refs 生成表单，值先取上一次已结束的运行的变量池（截断的不填）。
 * 提交 mode=single_node、node_inputs（键是引用）；RUN_INPUT_INVALID 标在 field 指的那一项下，
 * 412 同完整运行（再 flush 一次重发，还不行按冲突处理）。结果在画布上这个节点的「运行」页签里看。
 */
const props = defineProps<{
  agentId: string;
  nodeId: string;
  /** 先填的值取它的变量池：当前会话里最近一次已结束的运行 */
  prefillRunId: string | null;
  graph: Graph | null;
  session: DebugSession;
}>();

const emit = defineEmits<{
  /** 发起了试跑 */
  started: [];
  /** 关上了（动画结束后），调试面板据此卸掉弹窗 */
  closed: [];
}>();

// 这些错误下弹窗没用了：问题列表要看、节点已不在草稿里或不能试跑
const CLOSING_CODES: ReadonlySet<string> = new Set([
  'GRAPH_INVALID',
  'DEBUG_NODE_INVALID',
  'AGENT_NODE_NOT_FOUND',
]);

interface Prepared {
  refs: NodeRefsOut;
  pool: RunVariablesOut | null;
}

const { t } = useI18n();
const editor = useDraftEditorContext();
const names = useNodeNames();
const nodeName = useNodeName(() => props.graph);
const visible = ref(true);
const fields = shallowRef<readonly RefField[]>([]);
const values = ref<RefValues>({});
const fieldErrors = ref<Record<string, string>>({});
const formError = ref('');
const load = useLatestLoad({
  onError: (error) => {
    showProblem(error);
    close();
  },
});

const invalidJson = computed(() =>
  fields.value.some((field) => field.kind === 'json' && jsonInvalid(values.value[field.ref])),
);

function close(): void {
  visible.value = false;
}

// 先填的值拉不到时只是不填
function loadPool(signal: AbortSignal): Promise<RunVariablesOut | null> {
  const runId = props.prefillRunId;
  return runId ? getRunVariables(runId, signal).catch(() => null) : Promise.resolve(null);
}

async function prepare(signal: AbortSignal): Promise<Prepared | null> {
  if (!(await editor.flush())) {
    return null;
  }
  const [refs, pool] = await Promise.all([
    getNodeRefs(props.agentId, props.nodeId, signal),
    loadPool(signal),
  ]);
  return { refs, pool };
}

function apply(prepared: Prepared | null): void {
  if (!prepared) {
    ElMessage.warning(t('agentRuns.debug.notSaved'));
    close();
    return;
  }
  fields.value = refFields(prepared.refs.refs);
  values.value = prefillValues(fields.value, prepared.pool);
}

onMounted(() => void load.run(prepare, apply));

function labelOf(field: RefField): string {
  return `${names.sourceName(props.graph, field.namespace)} / ${field.name}`;
}

function errorOf(field: RefField): string {
  if (field.kind === 'json' && jsonInvalid(values.value[field.ref])) {
    return t('agentRuns.singleNode.invalidJson');
  }
  return fieldErrors.value[field.ref] ?? '';
}

// 改了哪一项就清掉它下面服务端给的错误
function setValue(field: RefField, value: unknown): void {
  values.value = { ...values.value, [field.ref]: value };
  fieldErrors.value = { ...fieldErrors.value, [field.ref]: '' };
}

function reportError(error: unknown): void {
  const problem = inputProblemOf(error);
  const field = problem?.field;
  if (problem && field && fields.value.some((item) => item.ref === field)) {
    fieldErrors.value = { [field]: problem.message };
  } else if (problem) {
    formError.value = problem.message;
  } else {
    reportRunError(error, editor);
    if (CLOSING_CODES.has(problemCode(error) ?? '')) {
      close();
    }
  }
}

async function submit(): Promise<void> {
  const nodeInputs = collectNodeInputs(fields.value, values.value);
  if (!nodeInputs) {
    return;
  }
  fieldErrors.value = {};
  formError.value = '';
  const result = await props.session.launch({
    mode: 'single_node',
    nodeId: props.nodeId,
    nodeInputs,
  });
  if (result.status === 'started') {
    emit('started');
  }
  if (result.status === 'started' || result.status === 'conflict') {
    close();
  } else if (result.status === 'failed') {
    reportError(result.error);
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('agentRuns.singleNode.title', { name: nodeName(nodeId) })"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
    @closed="emit('closed')"
  >
    <div v-loading="load.loading" class="single-node">
      <ElForm v-if="fields.length > 0" label-position="top" @submit.prevent>
        <ElFormItem v-for="field in fields" :key="field.ref" :error="errorOf(field)">
          <template #label>
            <span class="single-node__label">{{ labelOf(field) }}</span>
            <span v-if="field.type" class="single-node__type">
              {{ t(varTypeLabelKey(field.type)) }}
            </span>
          </template>
          <RefFieldInput
            :field="field"
            :value="values[field.ref]"
            :label="labelOf(field)"
            @update="(value) => setValue(field, value)"
          />
        </ElFormItem>
      </ElForm>
      <EmptyState v-else-if="!load.loading" :text="t('agentRuns.singleNode.noInputs')" />
    </div>
    <template #footer>
      <div class="single-node__footer">
        <span v-if="formError" class="single-node__problem">{{ formError }}</span>
        <ElButton @click="close">{{ t('common.cancel') }}</ElButton>
        <ElButton
          type="primary"
          :loading="session.starting"
          :disabled="load.loading || invalidJson"
          @click="submit"
        >
          {{ t('agentRuns.debug.run') }}
        </ElButton>
      </div>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.single-node {
  min-height: 80px;
  max-height: 60vh;
  overflow-y: auto;

  :deep(.el-form-item) {
    margin-bottom: 16px;
  }

  &__label {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  &__type {
    margin-left: 8px;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__footer {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: flex-end;
  }

  &__problem {
    flex: 1;
    font-size: 12px;
    color: var(--el-color-danger);
    text-align: left;
  }
}
</style>
