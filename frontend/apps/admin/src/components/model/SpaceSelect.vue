<script setup lang="ts">
import { ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useModelCatalog } from './useModelCatalog';

defineOptions({ name: 'SpaceSelect' });

/**
 * 选向量空间：值是空间 id，选项显示「名称 · 维度 · 类型」。
 * exclude 里的空间不列出（如换模型时排除当前空间）；当前值查不到时显示 #id。
 * @example <SpaceSelect v-model="form.space_id" :placeholder="t('…')" />
 */
const props = withDefaults(
  defineProps<{
    exclude?: readonly number[];
    placeholder?: string;
    ariaLabel?: string;
    /** 为 false 时不往下传：Element Plus 显式的 false 会盖过外层 ElForm 的禁用（useFormDisabled 用 ??） */
    disabled?: boolean;
  }>(),
  { exclude: () => [], placeholder: undefined, ariaLabel: undefined, disabled: false },
);

const model = defineModel<number | null>({ required: true });

const catalog = useModelCatalog();

const choices = computed(() =>
  catalog.spaces
    .filter((space) => !props.exclude.includes(space.id))
    .map((space) => ({
      value: space.id,
      label: `${space.name} · ${space.dims} · ${space.vector_type}`,
    })),
);

const orphan = computed(() => {
  const value = model.value;
  if (value === null || choices.value.some((c) => c.value === value)) {
    return undefined;
  }
  return { value, label: catalog.spaceLabel(value) };
});

function update(value: unknown): void {
  model.value = typeof value === 'number' ? value : null;
}
</script>

<template>
  <ElSelect
    :model-value="model ?? undefined"
    :placeholder="placeholder"
    :aria-label="ariaLabel ?? placeholder"
    :disabled="disabled || undefined"
    :loading="catalog.loading"
    filterable
    @update:model-value="update"
  >
    <ElOption v-if="orphan" :value="orphan.value" :label="orphan.label" />
    <ElOption v-for="c in choices" :key="c.value" :value="c.value" :label="c.label" />
  </ElSelect>
</template>
