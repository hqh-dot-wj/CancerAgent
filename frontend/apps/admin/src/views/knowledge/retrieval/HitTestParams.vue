<script setup lang="ts">
import {
  ElCollapse,
  ElCollapseItem,
  ElForm,
  ElFormItem,
  ElInputNumber,
  ElSwitch,
} from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { ModelTargetSelect, useModelCatalog } from '@/components/model';
import {
  defaultValue,
  PARAM_SPECS,
  type ParamSpec,
  type RetrievalOverrides,
} from './retrievalOptions';

/**
 * 「参数」折叠面板（默认收起）：每项为空时用知识库默认值，占位文字就是默认值；
 * 关掉重排后，重排模型、重排候选数、重排阈值不可改。
 */
const props = defineProps<{
  kb: KnowledgeBaseOut;
}>();

const overrides = defineModel<RetrievalOverrides>({ required: true });

const { t } = useI18n();
const catalog = useModelCatalog();
const open = ref<string[]>([]);

const rerankPlaceholder = computed(
  () =>
    catalog.targetLabel(props.kb.rerank_model_or_route) || t('kbRetrieval.params.systemDefault'),
);

function placeholder(spec: ParamSpec): string {
  const value = defaultValue(props.kb.retrieval_defaults, spec.key);
  return value === null ? t('kbRetrieval.params.unlimited') : String(value);
}

function lockedByRerank(spec: ParamSpec): boolean {
  return spec.rerankOnly && !overrides.value.rerank;
}

// 同一轮里连着改几项时（如输入后立即失焦），v-model 的值要等父组件重新渲染才更新；
// 在这里记住最新的一份再合并，后一项不会盖掉前一项
let latest = overrides.value;
watch(overrides, (value) => {
  latest = value;
});

function patch(change: Partial<RetrievalOverrides>): void {
  latest = { ...latest, ...change };
  overrides.value = latest;
}

function setNumber(spec: ParamSpec, value: number | null | undefined): void {
  patch({ [spec.key]: value ?? null });
}
</script>

<template>
  <ElCollapse v-model="open" class="hit-test-params">
    <ElCollapseItem :title="t('kbRetrieval.params.title')" name="params">
      <ElForm label-position="top" class="hit-test-params__grid" @submit.prevent>
        <ElFormItem :label="t('kbRetrieval.params.rerank')">
          <ElSwitch
            :model-value="overrides.rerank"
            :aria-label="t('kbRetrieval.params.rerank')"
            name="rerank"
            @update:model-value="patch({ rerank: Boolean($event) })"
          />
        </ElFormItem>
        <ElFormItem :label="t('kbRetrieval.params.rerank_model_or_route')">
          <ModelTargetSelect
            :model-value="overrides.rerank_model_or_route"
            category="rerank"
            :placeholder="rerankPlaceholder"
            :aria-label="t('kbRetrieval.params.rerank_model_or_route')"
            :disabled="!overrides.rerank"
            @update:model-value="patch({ rerank_model_or_route: $event })"
          />
        </ElFormItem>
        <ElFormItem
          v-for="spec in PARAM_SPECS"
          :key="spec.key"
          :label="t(`kbRetrieval.params.${spec.key}`)"
        >
          <ElInputNumber
            :model-value="overrides[spec.key]"
            :name="spec.key"
            :min="spec.min"
            :max="spec.max"
            :step="spec.step"
            :precision="spec.precision"
            :placeholder="placeholder(spec)"
            :aria-label="t(`kbRetrieval.params.${spec.key}`)"
            :disabled="lockedByRerank(spec)"
            :value-on-clear="null"
            controls-position="right"
            @update:model-value="setNumber(spec, $event)"
          />
        </ElFormItem>
      </ElForm>
    </ElCollapseItem>
  </ElCollapse>
</template>

<style scoped lang="scss">
.hit-test-params {
  &__grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
    gap: 0 16px;

    :deep(.el-input-number),
    :deep(.el-select) {
      width: 100%;
    }
  }
}
</style>
