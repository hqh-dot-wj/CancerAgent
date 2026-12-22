<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import ValueOrRefInput from '../../controls/ValueOrRefInput.vue';
import { configPointer, type GraphOp } from '../../dsl/graph';
import type { Graph, ValueOrRef } from '../../dsl/types';
import { CHAT_QUERY_INPUT, type SubflowInput } from './subflowConfig';

/**
 * 子流程节点的输入（admin-agent-v1.md 第 4.4 节）：目标的每个输入一个 ValueOrRefInput，问题按
 * /config/inputs/<输入名>（RFC 6901 转义）对上；必填的标星，缺了由发布校验报 SUBFLOW_INPUT_MISSING。
 * 对话型目标只有「用户问题」（query）。清空时删掉这个输入；目标已经没有的旧输入只能删。
 */
defineOptions({ name: 'SubflowInputs' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  items: readonly SubflowInput[];
  values: Readonly<Record<string, ValueOrRef>>;
  /** 目标是对话型：query 显示成「用户问题」 */
  chat: boolean;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const rows = computed(() =>
  props.items.map((item) => ({
    ...item,
    label:
      props.chat && item.name === CHAT_QUERY_INPUT ? t('agentNodes.subflow.query') : item.label,
    pointer: configPointer(['inputs', item.name]),
  })),
);

function set(name: string, value: ValueOrRef | null): void {
  emit('apply', configOp(props.nodeId, ['inputs', name], value ?? undefined));
}
</script>

<template>
  <IssueFormItem
    v-for="item in rows"
    :key="item.name"
    :node-id="nodeId"
    :path="item.pointer"
    :label="item.label"
    :required="item.required || undefined"
  >
    <div class="subflow-inputs__row">
      <ValueOrRefInput
        class="subflow-inputs__value"
        :graph="graph"
        :node-id="nodeId"
        :type="item.type"
        :model-value="values[item.name] ?? null"
        :aria-label="item.label"
        @update:model-value="set(item.name, $event)"
      />
      <ElButton
        v-if="item.extra"
        :icon="Delete"
        text
        :aria-label="t('agentNodes.subflow.remove')"
        :title="t('agentNodes.subflow.remove')"
        @click="set(item.name, null)"
      />
    </div>
  </IssueFormItem>
</template>

<style scoped lang="scss">
.subflow-inputs {
  &__row {
    display: flex;
    gap: 4px;
    align-items: center;
    width: 100%;
  }

  &__value {
    flex: 1;
    min-width: 0;
  }
}
</style>
