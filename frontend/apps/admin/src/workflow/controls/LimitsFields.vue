<script setup lang="ts">
import { ElInputNumber } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { type ConfigPath, configPointer, type GraphOp } from '../dsl/graph';
import type { NodeConfigOf } from '../dsl/types';
import { milestoneReached } from '../nodes/registry';
import { AGENT_LIMIT_SPECS, type AgentLimitKey, type AgentLimitSpec } from './bounds';
import { configOp } from './fieldPath';
import IssueFormItem from './IssueFormItem.vue';

/**
 * 智能体、技能节点的上限（config.limits）：最大步数、最多工具调用、最大输出 token，范围由数字框的 min、max 表达，
 * 技能节点给自己的 specs（默认值不同）。工具调用次数等 M2.3 有了工具才出现（按 CURRENT_MILESTONE）。
 * 都是必填，清空时回到后端的默认值。
 */
defineOptions({ name: 'LimitsFields' });

type AgentLimits = NonNullable<NodeConfigOf<'agent'>['limits']>;

const props = withDefaults(
  defineProps<{
    nodeId: string;
    limits?: Partial<AgentLimits> | null;
    specs?: readonly AgentLimitSpec[];
  }>(),
  { limits: null, specs: () => AGENT_LIMIT_SPECS },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const shown = computed(() => props.specs.filter((spec) => milestoneReached(spec.milestone)));

function path(key: AgentLimitKey): ConfigPath {
  return ['limits', key];
}

function set(key: AgentLimitKey, value: number | null | undefined, fallback: number): void {
  emit('apply', configOp(props.nodeId, path(key), value ?? fallback));
}
</script>

<template>
  <div class="limits-fields">
    <IssueFormItem
      v-for="spec in shown"
      :key="spec.key"
      :node-id="nodeId"
      :path="configPointer(path(spec.key))"
      :label="t(`agentNodes.fields.${spec.label}`)"
    >
      <ElInputNumber
        :model-value="limits?.[spec.key] ?? spec.fallback"
        :min="spec.min"
        :max="spec.max"
        :step="spec.step"
        :precision="0"
        :value-on-clear="spec.fallback"
        :aria-label="t(`agentNodes.fields.${spec.label}`)"
        controls-position="right"
        @change="set(spec.key, $event, spec.fallback)"
      />
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.limits-fields {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 0 16px;

  :deep(.el-input-number) {
    width: 100%;
  }
}
</style>
