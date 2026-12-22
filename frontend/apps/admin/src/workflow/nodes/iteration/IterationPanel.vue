<script setup lang="ts">
import { ElForm, ElInputNumber, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import VariableSelect from '../../controls/VariableSelect.vue';
import { BodyScope } from '../../controls/variableScope';
import type { Ref as VariableRef } from '../../dsl/types';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import {
  innerOutputs,
  ITEMS_TYPES,
  ON_ITEM_ERROR_DEFAULT,
  ON_ITEM_ERRORS,
  type OnItemError,
  OUTPUT_TYPES,
  PARALLELISM_DEFAULT,
  PARALLELISM_MAX,
  PARALLELISM_MIN,
} from './iteration';

/**
 * 迭代的配置面板（admin-agent-v1.md 第 4.4 节）：
 * - 列表：只列数组，候选是迭代节点自己能引用的（容器在主图里的上游）；
 * - 并行数 1–10，清空时回到 1；
 * - 收集的输出：每项跑完时取值，候选是直接放在容器里的节点的输出（BodyScope 里按 bodyVariables 列）；
 * - 某项出错时：终止、跳过、记为空。
 * 每个字段改一次 emit 一个 node.config 操作；disabled 时整张表单只读，也不 emit。
 */
defineOptions({ name: 'IterationPanel' });

const props = defineProps<NodePanelProps<'iteration'>>();

const emit = defineEmits<NodePanelEmits>();

const { t } = useI18n();
const config = computed(() => props.node.config);
const acceptOutput = computed(() => innerOutputs(props.graph, props.node.id));

function set(key: string, value: unknown): void {
  if (!props.disabled) {
    emit('apply', configOp(props.node.id, [key], value));
  }
}

function setRef(key: 'items' | 'output', value: VariableRef | null): void {
  set(key, value);
}

function setParallelism(value: number | null | undefined): void {
  set('parallelism', value ?? PARALLELISM_DEFAULT);
}

function setOnItemError(value: OnItemError): void {
  set('on_item_error', value);
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="iteration-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <IssueFormItem
      :node-id="node.id"
      path="/config/items"
      :label="t('agentContainers.iteration.items')"
    >
      <VariableSelect
        :model-value="config?.items ?? null"
        :graph="graph"
        :node-id="node.id"
        :types="ITEMS_TYPES"
        :aria-label="t('agentContainers.iteration.items')"
        @update:model-value="setRef('items', $event)"
      />
    </IssueFormItem>
    <IssueFormItem
      :node-id="node.id"
      path="/config/parallelism"
      :label="t('agentContainers.iteration.parallelism')"
    >
      <ElInputNumber
        :model-value="config?.parallelism ?? PARALLELISM_DEFAULT"
        :min="PARALLELISM_MIN"
        :max="PARALLELISM_MAX"
        :step="1"
        step-strictly
        :value-on-clear="PARALLELISM_DEFAULT"
        controls-position="right"
        :aria-label="t('agentContainers.iteration.parallelism')"
        @change="setParallelism"
      />
    </IssueFormItem>
    <BodyScope>
      <IssueFormItem
        :node-id="node.id"
        path="/config/output"
        :label="t('agentContainers.iteration.output')"
      >
        <VariableSelect
          :model-value="config?.output ?? null"
          :graph="graph"
          :node-id="node.id"
          :types="OUTPUT_TYPES"
          :accept="acceptOutput"
          :aria-label="t('agentContainers.iteration.output')"
          @update:model-value="setRef('output', $event)"
        />
      </IssueFormItem>
    </BodyScope>
    <IssueFormItem
      :node-id="node.id"
      path="/config/on_item_error"
      :label="t('agentContainers.iteration.onItemError')"
    >
      <ElSelect
        :model-value="config?.on_item_error ?? ON_ITEM_ERROR_DEFAULT"
        :aria-label="t('agentContainers.iteration.onItemError')"
        @update:model-value="setOnItemError"
      >
        <ElOption
          v-for="choice in ON_ITEM_ERRORS"
          :key="choice"
          :value="choice"
          :label="t(`agentContainers.iteration.onItemErrors.${choice}`)"
        />
      </ElSelect>
    </IssueFormItem>
  </ElForm>
</template>
