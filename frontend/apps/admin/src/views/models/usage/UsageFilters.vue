<script setup lang="ts">
import { ElDatePicker, ElOption, ElSelect, ElTag } from 'element-plus';
import { computed, shallowRef, type WritableComputedRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { listModels, listProviders, type ModelOut, type ProviderOut } from '@/api/modelHub';
import { UNLABELED_PURPOSE } from '@/api/modelHubUsage';
import FilterBar from '@/components/common/FilterBar.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import {
  isFutureDay,
  LAST_MONTH_DAYS,
  LAST_WEEK_DAYS,
  lastDays,
  USAGE_PURPOSES,
  USAGE_STATUSES,
  type UsageDimension,
  type UsageFilterValues,
  type UsageStatus,
  withDimension,
} from './usageQuery';
import { useUsageLabels } from './useUsageLabels';

/**
 * 用量页的筛选条：时间范围、供应商（只有 model.manage，供应商列表要 manage）、模型、用途、状态。
 * 点汇总表的行带进来、又没有下拉可放的条件（路由、知识库、用户、凭据）显示成可关闭的标签。
 * 每次改动都整体替换 v-model 的值。
 */
const props = defineProps<{
  canManage: boolean;
}>();

const values = defineModel<UsageFilterValues>({ required: true });

interface Choice {
  value: string;
  label: string;
}

const { t } = useI18n();
const { purposeLabel } = useUsageLabels();
const models = shallowRef<ModelOut[]>([]);
const providers = shallowRef<ProviderOut[]>([]);
// 选项加载失败时下拉为空，不另弹提示：同一页的读数加载会报出同样的问题
const options = useLatestLoad();

const shortcuts = computed(() => [
  { text: t('modelUsage.shortcuts.today'), value: () => lastDays(1) },
  { text: t('modelUsage.shortcuts.last7'), value: () => lastDays(LAST_WEEK_DAYS) },
  { text: t('modelUsage.shortcuts.last30'), value: () => lastDays(LAST_MONTH_DAYS) },
]);

/** 有下拉的维度 */
const selectDimensions = computed<UsageDimension[]>(() =>
  props.canManage ? ['provider', 'model', 'purpose'] : ['model', 'purpose'],
);

const range = computed({
  get: () => values.value.range,
  set: (next: [Date, Date]) => {
    values.value = { ...values.value, range: next };
  },
});

const status = computed({
  get: () => values.value.status || undefined,
  set: (next: UsageStatus | undefined) => {
    values.value = { ...values.value, status: next ?? '' };
  },
});

function dimensionModel(dimension: UsageDimension): WritableComputedRef<string | undefined> {
  return computed({
    get: () => values.value.dims[dimension],
    set: (next: string | undefined) => {
      values.value = withDimension(values.value, dimension, next);
    },
  });
}

const providerId = dimensionModel('provider');
const modelId = dimensionModel('model');
const purpose = dimensionModel('purpose');

/** 选项里没有当前值时（模型已删除、点汇总行带进来的）补上它，下拉里显示名称而不是 id */
function withCurrent(choices: Choice[], dimension: UsageDimension): Choice[] {
  const current = values.value.dims[dimension];
  if (!current || choices.some((choice) => choice.value === current)) {
    return choices;
  }
  return [...choices, { value: current, label: values.value.dimLabels[dimension] ?? current }];
}

const providerChoices = computed(() =>
  withCurrent(
    providers.value.map((item) => ({ value: item.id, label: item.name })),
    'provider',
  ),
);
const modelChoices = computed(() =>
  withCurrent(
    models.value.map((item) => ({ value: item.id, label: item.display_name })),
    'model',
  ),
);
const purposeChoices = computed<Choice[]>(() => [
  ...USAGE_PURPOSES.map((value) => ({ value, label: purposeLabel(value) })),
  { value: UNLABELED_PURPOSE, label: t('modelUsage.unlabeled') },
]);

const tags = computed(() =>
  (Object.keys(values.value.dims) as UsageDimension[])
    .filter((dimension) => values.value.dims[dimension])
    .filter((dimension) => !selectDimensions.value.includes(dimension))
    .map((dimension) => ({
      dimension,
      text: t('modelUsage.picked', {
        dimension: t(`modelUsage.dimensions.${dimension}`),
        value: values.value.dimLabels[dimension] ?? values.value.dims[dimension],
      }),
    })),
);

function drop(dimension: UsageDimension): void {
  values.value = withDimension(values.value, dimension, undefined);
}

void options.run(
  (signal) =>
    Promise.all([
      listModels(undefined, signal),
      props.canManage ? listProviders(signal) : Promise.resolve([]),
    ]),
  ([nextModels, nextProviders]) => {
    models.value = nextModels;
    providers.value = nextProviders;
  },
);
</script>

<template>
  <FilterBar>
    <ElDatePicker
      v-model="range"
      class="usage-filters__range"
      type="daterange"
      :clearable="false"
      :shortcuts="shortcuts"
      :disabled-date="isFutureDay"
      :start-placeholder="t('modelUsage.filters.start')"
      :end-placeholder="t('modelUsage.filters.end')"
    />
    <ElSelect
      v-if="canManage"
      v-model="providerId"
      class="usage-filters__provider"
      :placeholder="t('modelUsage.filters.provider')"
      :aria-label="t('modelUsage.filters.provider')"
      clearable
      filterable
    >
      <ElOption
        v-for="choice in providerChoices"
        :key="choice.value"
        :value="choice.value"
        :label="choice.label"
      />
    </ElSelect>
    <ElSelect
      v-model="modelId"
      class="usage-filters__model"
      :placeholder="t('modelUsage.filters.model')"
      :aria-label="t('modelUsage.filters.model')"
      clearable
      filterable
    >
      <ElOption
        v-for="choice in modelChoices"
        :key="choice.value"
        :value="choice.value"
        :label="choice.label"
      />
    </ElSelect>
    <ElSelect
      v-model="purpose"
      class="usage-filters__purpose"
      :placeholder="t('modelUsage.filters.purpose')"
      :aria-label="t('modelUsage.filters.purpose')"
      clearable
    >
      <ElOption
        v-for="choice in purposeChoices"
        :key="choice.value"
        :value="choice.value"
        :label="choice.label"
      />
    </ElSelect>
    <ElSelect
      v-model="status"
      class="usage-filters__status"
      :placeholder="t('modelUsage.filters.status')"
      :aria-label="t('modelUsage.filters.status')"
      clearable
    >
      <ElOption
        v-for="value in USAGE_STATUSES"
        :key="value"
        :value="value"
        :label="t(`modelUsage.status.${value}`)"
      />
    </ElSelect>
    <ElTag
      v-for="tag in tags"
      :key="tag.dimension"
      class="usage-filters__tag"
      closable
      disable-transitions
      @close="drop(tag.dimension)"
    >
      {{ tag.text }}
    </ElTag>
  </FilterBar>
</template>
