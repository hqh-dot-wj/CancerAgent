<script setup lang="ts">
import { ElOption, ElOptionGroup, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ModelCapability, ModelCategory } from '@/api/modelHub';
import { modelSupports, routeSupports } from './capability';
import { type TargetModel, type TargetRoute, useTargetCatalog } from './useTargetCatalog';

defineOptions({ name: 'ModelTargetSelect' });

/**
 * 选「模型或路由」：值是模型 id 或 @别名，null 表示不指定（用配置的默认值）。
 * 只列 category 相同且启用的；给了 capability 时只列有这项能力的（规则见 capability.ts），
 * 一项能力说不清的再用 accept 筛（参数是选项的值）。
 * 路由在前、模型在后。当前值不在选项里（被删、没有权限）时照样显示原文。
 * 选项来自页面提供的目录：智能体编辑器里只列有「使用」授权的（provideTargetCatalog）。
 * @example <ModelTargetSelect v-model="form.rerank_model_or_route" category="rerank" :placeholder="t('…')" />
 */
const props = withDefaults(
  defineProps<{
    category: ModelCategory;
    capability?: ModelCapability;
    accept?: (value: string) => boolean;
    placeholder?: string;
    /** 读屏读到的名称，默认同 placeholder */
    ariaLabel?: string;
    /** 为 false 时不往下传：Element Plus 显式的 false 会盖过外层 ElForm 的禁用（useFormDisabled 用 ??） */
    disabled?: boolean;
    clearable?: boolean;
  }>(),
  {
    capability: undefined,
    accept: undefined,
    placeholder: undefined,
    ariaLabel: undefined,
    disabled: false,
    clearable: true,
  },
);

const model = defineModel<string | null>({ required: true });

interface Choice {
  value: string;
  label: string;
}

const { t } = useI18n();
const catalog = useTargetCatalog();

function routeCapable(route: TargetRoute): boolean {
  const { capability } = props;
  return capability === undefined || routeSupports(route, capability, catalog.models);
}

function modelCapable(item: TargetModel): boolean {
  const { capability } = props;
  return capability === undefined || modelSupports(item, capability, catalog.models);
}

function accepted(choice: Choice): boolean {
  return props.accept?.(choice.value) ?? true;
}

const routeChoices = computed<Choice[]>(() =>
  catalog.routes
    .filter((route) => route.category === props.category && route.status === 'enabled')
    .filter(routeCapable)
    .map((route) => ({ value: route.alias, label: route.alias }))
    .filter(accepted),
);

const modelChoices = computed<Choice[]>(() =>
  catalog.models
    .filter((item) => item.category === props.category && item.status === 'enabled')
    .filter(modelCapable)
    .map((item) => ({ value: item.id, label: `${item.display_name} · ${item.model_name}` }))
    .filter(accepted),
);

/** 当前值不在选项里时补一项原文，免得输入框里显示成一串 id */
const orphan = computed<Choice | undefined>(() => {
  const value = model.value;
  if (!value) {
    return undefined;
  }
  const known = [...routeChoices.value, ...modelChoices.value].some((c) => c.value === value);
  return known ? undefined : { value, label: catalog.targetLabel(value) };
});

/** ElSelect 清空时给 ''（或 undefined），统一成 null */
function update(value: unknown): void {
  model.value = typeof value === 'string' && value ? value : null;
}
</script>

<template>
  <ElSelect
    :model-value="model ?? ''"
    :placeholder="placeholder"
    :aria-label="ariaLabel ?? placeholder"
    :disabled="disabled || undefined"
    :clearable="clearable"
    :loading="catalog.loading"
    filterable
    @update:model-value="update"
  >
    <ElOption v-if="orphan" :value="orphan.value" :label="orphan.label" />
    <ElOptionGroup v-if="routeChoices.length > 0" :label="t('modelPicker.routes')">
      <ElOption v-for="c in routeChoices" :key="c.value" :value="c.value" :label="c.label" />
    </ElOptionGroup>
    <ElOptionGroup v-if="modelChoices.length > 0" :label="t('modelPicker.models')">
      <ElOption v-for="c in modelChoices" :key="c.value" :value="c.value" :label="c.label" />
    </ElOptionGroup>
  </ElSelect>
</template>
