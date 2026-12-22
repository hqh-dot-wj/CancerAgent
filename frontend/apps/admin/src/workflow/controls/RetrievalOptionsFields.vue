<script setup lang="ts">
import { ElInputNumber, ElSwitch } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { RetrievalOptions } from '@/api/knowledgeRetrieval';
import { PARAM_SPECS, type ParamSpec } from '@/views/knowledge/retrieval/retrievalOptions';
import { type ConfigPath, configPointer, type GraphOp } from '../dsl/graph';
import { configOp } from './fieldPath';
import IssueFormItem from './IssueFormItem.vue';

/**
 * 检索参数（admin-agent-v1.md 第 4.5 节）：重排开关和 PARAM_SPECS 里的数值项，范围同命中测试。
 * 智能体可以绑多个库，没有统一的默认值：留空的项用各库自己的，占位写「默认」。
 * 名称沿用命中测试的文案（kbRetrieval.params.*），两处叫法一致。只在开启重排时生效的项随开关禁用。
 */
defineOptions({ name: 'RetrievalOptionsFields' });

const props = withDefaults(
  defineProps<{
    nodeId: string;
    /** options 在 config 里的路径：智能体是 ['knowledge', 'options']，知识检索节点是 ['options'] */
    base: ConfigPath;
    options?: RetrievalOptions | null;
  }>(),
  { options: null },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const rerank = computed(() => props.options?.rerank ?? true);

function path(key: string): ConfigPath {
  return [...props.base, key];
}

function apply(key: string, value: unknown): void {
  emit('apply', configOp(props.nodeId, path(key), value));
}

function valueOf(spec: ParamSpec): number | null {
  return props.options?.[spec.key] ?? null;
}
</script>

<template>
  <div class="retrieval-options-fields">
    <IssueFormItem
      :node-id="nodeId"
      :path="configPointer(path('rerank'))"
      :label="t('kbRetrieval.params.rerank')"
    >
      <ElSwitch
        :model-value="rerank"
        :aria-label="t('kbRetrieval.params.rerank')"
        @update:model-value="apply('rerank', Boolean($event))"
      />
    </IssueFormItem>
    <IssueFormItem
      v-for="spec in PARAM_SPECS"
      :key="spec.key"
      :node-id="nodeId"
      :path="configPointer(path(spec.key))"
      :label="t(`kbRetrieval.params.${spec.key}`)"
    >
      <!-- 不因重排禁用时传 undefined，交给 ElForm 的 disabled（显式的 false 会盖过它） -->
      <ElInputNumber
        :model-value="valueOf(spec)"
        :min="spec.min"
        :max="spec.max"
        :step="spec.step"
        :precision="spec.precision"
        :value-on-clear="null"
        :disabled="(spec.rerankOnly && !rerank) || undefined"
        :placeholder="t('agentNodes.values.default')"
        :aria-label="t(`kbRetrieval.params.${spec.key}`)"
        controls-position="right"
        @change="apply(spec.key, $event ?? null)"
      />
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.retrieval-options-fields {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 0 16px;

  :deep(.el-input-number) {
    width: 100%;
  }
}
</style>
