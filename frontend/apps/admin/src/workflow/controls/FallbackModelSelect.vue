<script setup lang="ts">
import { ElOption, ElOptionGroup, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ModelCapability } from '@/api/modelHub';
import { useTargetCatalog } from '@/components/model';
import { FALLBACK_MODELS_MAX } from './bounds';
import { llmModelChoices, llmRouteChoices, type TargetChoice } from './modelChoices';

/**
 * 备用模型：多选，最多 3 个，选项同主模型（ModelTargetSelect 只能单选）。主模型不在选项里。
 * 已选、却不在选项里的（没有使用权、停用、删了）照样保留，显示原文；有这样的项时整个控件标红。
 */
defineOptions({ name: 'FallbackModelSelect' });

const props = withDefaults(
  defineProps<{
    modelValue: readonly string[];
    /** 主模型，不在选项里 */
    primary?: string | null;
    capability?: ModelCapability;
    placeholder?: string;
    disabled?: boolean;
  }>(),
  { primary: null, capability: undefined, placeholder: undefined, disabled: false },
);

const emit = defineEmits<{ 'update:modelValue': [value: string[]] }>();

const { t } = useI18n();
const catalog = useTargetCatalog();

const routes = computed(() =>
  llmRouteChoices(catalog, props.capability).filter((c) => c.value !== props.primary),
);
const models = computed(() =>
  llmModelChoices(catalog, props.capability).filter((c) => c.value !== props.primary),
);

const orphans = computed<TargetChoice[]>(() => {
  const known = new Set([...routes.value, ...models.value].map((choice) => choice.value));
  return props.modelValue
    .filter((value) => !known.has(value))
    .map((value) => ({ value, label: catalog.targetLabel(value) }));
});

/** 目录还在加载、或加载失败时不标红，免得什么都是红的 */
const unusable = computed(() => !catalog.loading && !catalog.failed && orphans.value.length > 0);
</script>

<template>
  <!-- disabled 为 false 时传 undefined：Element Plus 的 useFormDisabled 用 ??，显式的 false 会盖过 ElForm 的 disabled -->
  <ElSelect
    :model-value="[...modelValue]"
    class="fallback-model-select"
    :class="{ 'is-unusable': unusable }"
    multiple
    filterable
    :multiple-limit="FALLBACK_MODELS_MAX"
    :placeholder="placeholder"
    :aria-label="placeholder"
    :disabled="disabled || undefined"
    :loading="catalog.loading"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <ElOption v-for="c in orphans" :key="c.value" :value="c.value" :label="c.label" />
    <ElOptionGroup v-if="routes.length > 0" :label="t('modelPicker.routes')">
      <ElOption v-for="c in routes" :key="c.value" :value="c.value" :label="c.label" />
    </ElOptionGroup>
    <ElOptionGroup v-if="models.length > 0" :label="t('modelPicker.models')">
      <ElOption v-for="c in models" :key="c.value" :value="c.value" :label="c.label" />
    </ElOptionGroup>
  </ElSelect>
</template>

<style scoped lang="scss">
.fallback-model-select {
  width: 100%;

  &.is-unusable {
    --el-border-color: var(--el-color-danger);
    --el-border-color-hover: var(--el-color-danger);
  }
}
</style>
