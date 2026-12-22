<script setup lang="ts">
import { ElForm } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AgentIoOut } from '@/api/agents';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { configOp } from '../../controls/fieldPath';
import FieldGroup from '../../controls/FieldGroup.vue';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import AgentTargetSelect from './AgentTargetSelect.vue';
import { agentIoOf, agentIoProblem, refreshAgentIo, useAgentIo } from './agentIo';
import {
  emptySubflowConfig,
  inputsOf,
  refreshed,
  sameConfig,
  type SubflowConfig,
  withTarget,
} from './subflowConfig';
import SubflowInputs from './SubflowInputs.vue';
import SubflowOutputs from './SubflowOutputs.vue';

/**
 * 子流程节点的配置面板（agent-v1.md 第 28.1 节，admin-agent-v1.md 第 4.4 节）：目标智能体（自己能用、
 * 发布过的），「输入字段」按目标当前版本的 io-schema 逐个生成，「输出」是 output_fields 和「刷新」。
 * 选目标时先取 io-schema，取回来再一次写整份配置（输入清空，输出按目标写）；取的时候选择框先显示新目标。
 * 目标被拒（不存在、不能用、没发布）时就地标在目标上。「刷新」重取 io-schema，按目标当前版本重写输出、
 * 去掉目标已经没有的输入；没变时不发操作。其余每个字段改一次 emit 一个；disabled 时只读，不 emit。
 */
defineOptions({ name: 'SubflowPanel' });

const props = defineProps<NodePanelProps<'subflow'>>();

const emit = defineEmits<NodePanelEmits>();

const { t } = useI18n();
const config = computed<SubflowConfig>(() => props.node.config ?? emptySubflowConfig());
const agentId = computed(() => config.value.agent_id);
const io = computed(() => agentIoOf(agentId.value));
const values = computed(() => config.value.inputs ?? {});
const inputs = computed(() => inputsOf(io.value, values.value));
const problem = computed(() => agentIoProblem(agentId.value));
const targetError = computed(() => (problem.value ? t(`agentIssues.${problem.value}`) : ''));

useAgentIo(() => [agentId.value]);

/** 选中了、还在取 io-schema 的目标；「刷新」时为 null */
const pending = ref<string | null>(null);
const loading = useLatestLoad({ onError: showProblem });
const shownId = computed(() => (loading.loading && pending.value) || agentId.value);
const refreshing = computed(() => loading.loading && pending.value === null);

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

function replace(next: SubflowConfig): void {
  if (!sameConfig(next, config.value)) {
    apply(configOp(props.node.id, [], next));
  }
}

function setTarget(id: string): void {
  if (props.disabled || id === shownId.value) {
    return;
  }
  pending.value = id;
  void loading.run(
    () => refreshAgentIo(id),
    (next) => replace(withTarget(config.value, id, next)),
  );
}

function refresh(): void {
  const id = agentId.value;
  if (props.disabled || !id) {
    return;
  }
  pending.value = null;
  void loading.run(
    () => refreshAgentIo(id),
    (next: AgentIoOut | null) => {
      // 取回来之前换了目标：这次的结果不算
      if (next && config.value.agent_id === id) {
        replace(refreshed(config.value, next));
      }
    },
  );
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="subflow-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <IssueFormItem
      :node-id="node.id"
      path="/config/agent_id"
      :label="t('agentNodes.fields.targetAgent')"
      :local-error="targetError"
    >
      <AgentTargetSelect
        :model-value="shownId"
        :placeholder="t('agentNodes.fields.targetAgent')"
        @update:model-value="setTarget"
      />
    </IssueFormItem>
    <FieldGroup v-if="inputs.length > 0" :title="t('agentNodes.groups.inputs')">
      <SubflowInputs
        :graph="graph"
        :node-id="node.id"
        :items="inputs"
        :values="values"
        :chat="io?.kind === 'chat'"
        @apply="apply"
      />
    </FieldGroup>
    <FieldGroup :title="t('agentNodes.groups.output')">
      <SubflowOutputs
        :node-id="node.id"
        :fields="config.output_fields ?? []"
        :io="io"
        :can-refresh="agentId !== ''"
        :refreshing="refreshing"
        @refresh="refresh"
      />
    </FieldGroup>
  </ElForm>
</template>
