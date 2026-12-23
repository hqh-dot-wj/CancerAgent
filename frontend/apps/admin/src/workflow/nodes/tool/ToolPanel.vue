<script setup lang="ts">
import { ElForm, ElInputNumber, ElOption, ElSelect } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import { operationStatusKey, toolUsable } from '@/views/agents/bindings/bindingForm';
import { isOfKind } from '@/views/agents/bindings/bindingKinds';
import { useAgentTools } from '@/views/agents/bindings/useAgentTools';
import { configOp } from '../../controls/fieldPath';
import FieldGroup from '../../controls/FieldGroup.vue';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import { outputFieldsOf, sameOutputFields } from './outputFields';
import ToolArguments from './ToolArguments.vue';
import {
  argumentsOf,
  bindingLabel,
  operationLabel,
  operationOf,
  timeoutMax,
  TOOL_TIMEOUT_MIN_MS,
  TOOL_TIMEOUT_STEP_MS,
  type ToolConfig,
  withBinding,
  withOperation,
} from './toolConfig';
import ToolOutputs from './ToolOutputs.vue';

/**
 * 工具节点的配置面板（admin-agent-v1.md 第 4.4、17 节）：工具（这个智能体的绑定，不列技能）、操作、超时，
 * 「参数」按操作的 input_schema 逐个生成，「输出」是 output_fields 和「刷新输出」。
 * 操作的结构从页面提供的绑定列表取（useAgentTools），不进画布的数据；没有列表时只能看配置里的值。
 * 换绑定、换操作是一个操作改整份配置（参数、超时、输出跟着清空或重算），其余每个字段改一次 emit 一个；
 * disabled 时整张表单只读，也不 emit。
 */
defineOptions({ name: 'ToolPanel' });

const props = defineProps<NodePanelProps<'tool'>>();

const emit = defineEmits<NodePanelEmits>();

const { t } = useI18n();
const tools = useAgentTools();
tools?.bindings.ensure();
const refreshing = ref(false);

const config = computed<ToolConfig>(() => props.node.config ?? { binding_id: '', operation: '' });
/** 技能归技能节点用；当前选的是技能时（手写的图）照样列出名字 */
const bindings = computed(() =>
  (tools?.bindings.items.value ?? []).filter(
    (item) => isOfKind(item, 'tool') || item.id === config.value.binding_id,
  ),
);
const loading = computed(() => tools?.bindings.load.loading ?? false);
const binding = computed(() => tools?.bindings.byId(config.value.binding_id));
const operations = computed(() => binding.value?.operations ?? []);
const operation = computed(() => operationOf(binding.value, config.value.operation));
const values = computed(() => config.value.arguments ?? {});
const args = computed(() => argumentsOf(operation.value?.input_schema, values.value));
const timeoutPlaceholder = computed(() =>
  operation.value ? String(operation.value.timeout_ms) : t('agentNodes.values.default'),
);

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

function setBinding(id: string): void {
  if (id !== config.value.binding_id) {
    apply(configOp(props.node.id, [], withBinding(config.value, id)));
  }
}

function setOperation(name: string): void {
  const next = operationOf(binding.value, name);
  if (next && name !== config.value.operation) {
    apply(configOp(props.node.id, [], withOperation(config.value, next)));
  }
}

function setTimeoutMs(value: number | null | undefined): void {
  apply(configOp(props.node.id, ['timeout_ms'], value ?? null));
}

/** 重拉绑定（定义可能在别处被复核、改过），按操作现在的输出结构重算；没变时不发操作 */
async function refreshOutputs(): Promise<void> {
  if (!tools) {
    return;
  }
  refreshing.value = true;
  try {
    await tools.bindings.reload();
  } finally {
    refreshing.value = false;
  }
  const current = operation.value;
  const fields = current ? outputFieldsOf(current.output_schema) : null;
  if (fields && !sameOutputFields(config.value.output_fields ?? [], fields)) {
    apply(configOp(props.node.id, ['output_fields'], fields));
  }
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="tool-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <IssueFormItem
      :node-id="node.id"
      path="/config/binding_id"
      :label="t('agentNodes.fields.tool')"
    >
      <ElSelect
        :model-value="config.binding_id"
        filterable
        :loading="loading"
        :placeholder="t('agentNodes.fields.tool')"
        :aria-label="t('agentNodes.fields.tool')"
        :no-data-text="t('agentNodes.tool.noBindings')"
        @update:model-value="setBinding"
      >
        <ElOption
          v-for="item in bindings"
          :key="item.id"
          :value="item.id"
          :label="bindingLabel(item, bindings)"
          :disabled="(!toolUsable(item) && item.id !== config.binding_id) || undefined"
        >
          <span class="tool-panel__option">
            <span class="tool-panel__option-name">{{ bindingLabel(item, bindings) }}</span>
            <StatusTag
              v-if="!toolUsable(item)"
              :label="t(`agentTools.bindings.status.${item.tool.status}`)"
            />
          </span>
        </ElOption>
      </ElSelect>
    </IssueFormItem>
    <IssueFormItem
      :node-id="node.id"
      path="/config/operation"
      :label="t('agentNodes.fields.operation')"
    >
      <ElSelect
        :model-value="config.operation"
        filterable
        :placeholder="t('agentNodes.fields.operation')"
        :aria-label="t('agentNodes.fields.operation')"
        :no-data-text="t('agentNodes.tool.noOperations')"
        @update:model-value="setOperation"
      >
        <ElOption
          v-for="item in operations"
          :key="item.operation"
          :value="item.operation"
          :label="operationLabel(item)"
          :disabled="(!item.available && item.operation !== config.operation) || undefined"
        >
          <span class="tool-panel__option">
            <span class="tool-panel__option-name">{{ operationLabel(item) }}</span>
            <StatusTag
              v-if="!item.available"
              tone="warning"
              :label="t(operationStatusKey(item.unavailable_code))"
            />
          </span>
        </ElOption>
      </ElSelect>
    </IssueFormItem>
    <IssueFormItem
      :node-id="node.id"
      path="/config/timeout_ms"
      :label="t('agentNodes.fields.toolTimeout')"
    >
      <ElInputNumber
        :model-value="config.timeout_ms ?? null"
        :min="TOOL_TIMEOUT_MIN_MS"
        :max="timeoutMax(operation)"
        :step="TOOL_TIMEOUT_STEP_MS"
        :value-on-clear="null"
        controls-position="right"
        :placeholder="timeoutPlaceholder"
        :aria-label="t('agentNodes.fields.toolTimeout')"
        @change="setTimeoutMs"
      />
    </IssueFormItem>
    <FieldGroup v-if="args.length > 0" :title="t('agentNodes.groups.arguments')">
      <ToolArguments
        :graph="graph"
        :node-id="node.id"
        :items="args"
        :values="values"
        @apply="apply"
      />
    </FieldGroup>
    <FieldGroup :title="t('agentNodes.groups.output')">
      <ToolOutputs
        :node-id="node.id"
        :fields="config.output_fields ?? []"
        :operation="operation ?? null"
        :refreshing="refreshing"
        @refresh="refreshOutputs"
      />
    </FieldGroup>
  </ElForm>
</template>

<style scoped lang="scss">
.tool-panel {
  :deep(.el-select),
  :deep(.el-input-number) {
    width: 100%;
  }

  &__option {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
  }

  &__option-name {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }
}
</style>
