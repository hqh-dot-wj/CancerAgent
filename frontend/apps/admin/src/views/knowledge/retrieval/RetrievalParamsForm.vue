<script setup lang="ts">
import { ElForm, ElFormItem, ElInputNumber, ElSwitch } from 'element-plus';
import { computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { ModelTargetSelect, useModelCatalog } from '@/components/model';
import { useModelDefaultsStore } from '../modelDefaults';
import { kbAllows } from '../tabs';
import {
  defaultValue,
  PARAM_SPECS,
  type ParamSpec,
  type RetrievalOverrides,
  rewriteOn,
} from './retrievalOptions';
import TagFilterSelect from './TagFilterSelect.vue';

/**
 * 检索参数表单：命中测试的「参数」面板和「带参数运行」评测共用。每项为空时用知识库默认值。
 * - 自选重排、改写模型要 edit（只有 view 时后端 403 HIT_TEST_MODEL_OVERRIDE_FORBIDDEN），没有 edit 时不出现；
 * - 改写要有模型：库上配了改写模型，或有 edit 的人自选了模型，开关才能打开，否则开关旁就近提示。
 * 注意保持 rerank 开关在第一位，兼容测试按首个 .el-switch 切换重排。
 */
const props = defineProps<{
  kb: KnowledgeBaseOut;
}>();

const overrides = defineModel<RetrievalOverrides>({ required: true });

const { t } = useI18n();
const catalog = useModelCatalog();
const defaults = useModelDefaultsStore();
void defaults.load();
const editable = computed(() => kbAllows(props.kb, 'edit'));

/** 库上选了重排模型就写它；没选时看平台配没配默认 */
const rerankPlaceholder = computed(
  () =>
    catalog.targetLabel(props.kb.rerank_model_or_route) ||
    t(
      defaults.configured('rerank')
        ? 'kbRetrieval.params.systemDefault'
        : 'kbRetrieval.params.notConfigured',
    ),
);
const queryPlaceholder = computed(
  () => catalog.targetLabel(props.kb.query_model_or_route) || t('kbRetrieval.params.notConfigured'),
);
const rewriteModel = computed(
  () => (editable.value && overrides.value.query_model_or_route) || props.kb.query_model_or_route,
);
const rewriteValue = computed(() => rewriteOn(overrides.value, props.kb.retrieval_defaults));
// 没有模型时开关不能打开；已经开着（库默认开）时仍可关掉
const rewriteLocked = computed(() => !rewriteModel.value && !rewriteValue.value);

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
  <ElForm label-position="top" class="retrieval-params" @submit.prevent>
    <ElFormItem :label="t('kbRetrieval.params.rerank')">
      <ElSwitch
        :model-value="overrides.rerank"
        :aria-label="t('kbRetrieval.params.rerank')"
        name="rerank"
        @update:model-value="patch({ rerank: Boolean($event) })"
      />
    </ElFormItem>
    <ElFormItem v-if="editable" :label="t('kbRetrieval.params.rerank_model_or_route')">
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
      <TagFilterSelect
        :model-value="overrides.tags"
        :kb-id="kb.id"
        @update:model-value="patch({ tags: $event })"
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
      <span class="retrieval-params__rewrite">
        <ElSwitch
          :model-value="rewriteValue"
          name="rewrite_query"
          :aria-label="t('kbRetrieval.params.rewrite_query')"
          :disabled="rewriteLocked"
          @update:model-value="patch({ rewrite_query: Boolean($event) })"
        />
        <span v-if="rewriteLocked" class="retrieval-params__hint">
          {{ t('kbRetrieval.params.noRewriteModel') }}
        </span>
      </span>
    </ElFormItem>
    <ElFormItem v-if="editable" :label="t('kbRetrieval.params.query_model_or_route')">
      <ModelTargetSelect
        :model-value="overrides.query_model_or_route"
        category="llm"
        :placeholder="queryPlaceholder"
        :aria-label="t('kbRetrieval.params.query_model_or_route')"
        @update:model-value="patch({ query_model_or_route: $event })"
      />
    </ElFormItem>
  </ElForm>
</template>

<style scoped lang="scss">
.retrieval-params {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 0 16px;

  :deep(.el-input-number),
  :deep(.el-select) {
    width: 100%;
  }

  &__rewrite {
    display: inline-flex;
    gap: 8px;
    align-items: center;
  }

  &__hint {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
