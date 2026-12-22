<script setup lang="ts">
import { ElInputNumber } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { GraphOp } from '../dsl/graph';
import { HISTORY_TURNS_MAX } from './bounds';
import { configOp } from './fieldPath';
import IssueFormItem from './IssueFormItem.vue';

/**
 * 带上最近几轮对话（config.history_turns，0–20）：智能体、大模型、问题分类节点都有，
 * 只有对话型能大于 0，所以只在对话型里放（由调用方判断）。清空时回到 0。
 */
defineOptions({ name: 'HistoryTurnsField' });

const props = withDefaults(defineProps<{ nodeId: string; value?: number | null }>(), {
  value: null,
});

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();

function set(value: number | null | undefined): void {
  emit('apply', configOp(props.nodeId, ['history_turns'], value ?? 0));
}
</script>

<template>
  <IssueFormItem
    :node-id="nodeId"
    path="/config/history_turns"
    :label="t('agentNodes.fields.historyTurns')"
  >
    <ElInputNumber
      :model-value="value ?? 0"
      :min="0"
      :max="HISTORY_TURNS_MAX"
      :precision="0"
      :value-on-clear="0"
      :aria-label="t('agentNodes.fields.historyTurns')"
      controls-position="right"
      @change="set"
    />
  </IssueFormItem>
</template>
