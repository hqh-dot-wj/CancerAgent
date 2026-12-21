<script setup lang="ts">
import {
  ElCollapse,
  ElCollapseItem,
  ElForm,
  ElFormItem,
  ElInput,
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
 * 「参数」折叠面板（默认收起）：每项为空时用知识库默认值；
 * 注意保持 rerank 开关在第一位，兼容测试按首个 .el-switch 切换重排。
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
        <ElFormItem :label="t('kbRetrieval.params.tags')">
          <ElInput
            :model-value="overrides.tags_text"
            name="tags_text"
            clearable
            :aria-label="t('kbRetrieval.params.tags')"
            @update:model-value="patch({ tags_text: String($event ?? '') })"
          />
        </ElFormItem>
        <ElFormItem :label="t('kbRetrieval.params.include_expired')">
          <ElSwitch
            :model-value="overrides.include_expired"
            name="include_expired"
            :aria-label="t('kbRetrieval.params.include_expired')"
            @update:model-value="patch({ include_expired: Boolean($event) })"
          />
        </ElFormItem>
        <ElFormItem :label="t('kbRetrieval.params.rewrite_query')">
          <ElSwitch
            :model-value="overrides.rewrite_query"
            name="rewrite_query"
            :aria-label="t('kbRetrieval.params.rewrite_query')"
            @update:model-value="patch({ rewrite_query: Boolean($event) })"
          />
        </ElFormItem>
        <ElFormItem :label="t('kbRetrieval.params.query_model_or_route')">
          <ModelTargetSelect
            :model-value="overrides.query_model_or_route"
            category="llm"
            :placeholder="t('kbRetrieval.params.systemDefault')"
            :aria-label="t('kbRetrieval.params.query_model_or_route')"
            :disabled="!overrides.rewrite_query"
            @update:model-value="patch({ query_model_or_route: $event })"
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
