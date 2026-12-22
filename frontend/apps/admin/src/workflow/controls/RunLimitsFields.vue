<script setup lang="ts">
import { ElInputNumber } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { LimitBounds } from '@/api/agents';
import type { GraphOp } from '../dsl/graph';
import type { GraphLimits } from '../dsl/types';
import { RUN_LIMIT_MIN, RUN_LIMIT_SPECS, type RunLimitKey } from './bounds';
import { graphLimitPointer } from './fieldPath';
import IssueFormItem from './IssueFormItem.vue';

/**
 * 整次运行的上限（图上的 limits，admin-agent-v1.md 第 3.3 节）：可清空，空时用平台默认值，
 * 占位文字就是这个默认值；最大值取草稿接口的 limit_bounds（平台默认值的 2 倍，按智能体类型给）。
 * 版本的只读查看不给 bounds，就不限最大值、不写占位。
 */
defineOptions({ name: 'RunLimitsFields' });

const props = withDefaults(
  defineProps<{
    limits?: GraphLimits | null;
    bounds?: LimitBounds | null;
  }>(),
  { limits: null, bounds: null },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();

function maxOf(key: RunLimitKey): number | undefined {
  return props.bounds?.[key].max;
}

function placeholderOf(key: RunLimitKey): string {
  const fallback = props.bounds?.[key].default;
  return fallback === undefined ? '' : String(fallback);
}

function set(key: RunLimitKey, value: number | null | undefined): void {
  emit('apply', { type: 'graph.limits', name: key, value: value ?? null });
}
</script>

<template>
  <div class="run-limits-fields">
    <IssueFormItem
      v-for="spec in RUN_LIMIT_SPECS"
      :key="spec.key"
      :node-id="null"
      :path="graphLimitPointer(spec.key)"
      :label="t(`agentNodes.fields.${spec.label}`)"
    >
      <ElInputNumber
        :model-value="limits?.[spec.key] ?? null"
        :min="RUN_LIMIT_MIN"
        :max="maxOf(spec.key)"
        :step="spec.step"
        :precision="0"
        :value-on-clear="null"
        :placeholder="placeholderOf(spec.key)"
        :aria-label="t(`agentNodes.fields.${spec.label}`)"
        controls-position="right"
        @change="set(spec.key, $event)"
      />
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.run-limits-fields {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 0 16px;

  :deep(.el-input-number) {
    width: 100%;
  }
}
</style>
