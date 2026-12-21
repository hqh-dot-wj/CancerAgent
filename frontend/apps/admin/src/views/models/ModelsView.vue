<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { EMPTY_VALUE } from '@agent-platform/shared';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElMessage, ElOption, ElSelect, ElTableColumn } from 'element-plus';
import { computed, reactive, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  listPresets,
  listProviders,
  type ModelOut,
  type ProviderOut,
  type ProviderPresetOut,
  testModel,
} from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import FilterBar from '@/components/common/FilterBar.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { provideModelCatalog } from '@/components/model';
import { useLatestLoad } from '@/composables/useLatestLoad';
import ModelCreateDialog from './list/ModelCreateDialog.vue';
import { filterModels, type ModelFilters, providerChoices, providerLabel } from './list/modelForm';
import HubTable from './shared/HubTable.vue';
import { MODEL_CATEGORIES } from './shared/options';
import ResourceStatusTag from './shared/ResourceStatusTag.vue';

/**
 * 模型页（要 model.read）：按类别、供应商在前端过滤。
 * 有 model.manage 时另取供应商与预设：表格显示供应商名称，新建弹窗用它们；没有时供应商列显示 id。
 */
defineOptions({ name: 'ModelListView' });

const { t } = useI18n();
const { has } = useCan();
const catalog = provideModelCatalog();
const providers = shallowRef<ProviderOut[]>([]);
const presets = shallowRef<ProviderPresetOut[]>([]);
const references = useLatestLoad({ onError: showProblem });
const filters = reactive<ModelFilters>({ category: '', providerId: '' });
const testing = reactive(new Set<string>());
const creating = ref(false);

const canManage = computed(() => has('model.manage'));
const rows = computed(() => filterModels(catalog.models, filters));
const providerOptions = computed(() => providerChoices(catalog.models, providers.value));

function loadReferences(): void {
  if (!canManage.value) {
    return;
  }
  void references.run(
    (signal) => Promise.all([listProviders(signal), listPresets(signal)]),
    ([nextProviders, nextPresets]) => {
      providers.value = nextProviders;
      presets.value = nextPresets;
    },
  );
}

/** 连不通时接口也返回 200：ok 为假，detail 是原因 */
async function runTest(model: ModelOut): Promise<void> {
  testing.add(model.id);
  try {
    const result = await testModel(model.id);
    if (result.ok) {
      ElMessage.success(t('models.list.testOk', { ms: Math.round(result.latency_ms) }));
    } else {
      ElMessage.error(result.detail);
    }
  } catch (error) {
    showProblem(error);
  } finally {
    testing.delete(model.id);
  }
}

function onCreated(): void {
  void catalog.reload();
}

loadReferences();
</script>

<template>
  <div class="models-view">
    <PageHeader :title="t('menus.modelList')">
      <template #actions>
        <Can perm="model.manage">
          <ElButton type="primary" :icon="Plus" @click="creating = true">
            {{ t('models.list.create') }}
          </ElButton>
        </Can>
      </template>
    </PageHeader>
    <FilterBar>
      <ElSelect
        v-model="filters.category"
        class="models-view__category"
        :placeholder="t('models.list.categoryFilter')"
        :aria-label="t('models.list.categoryFilter')"
        clearable
      >
        <ElOption
          v-for="value in MODEL_CATEGORIES"
          :key="value"
          :value="value"
          :label="t(`models.category.${value}`)"
        />
      </ElSelect>
      <ElSelect
        v-model="filters.providerId"
        class="models-view__provider"
        :placeholder="t('models.list.providerFilter')"
        :aria-label="t('models.list.providerFilter')"
        clearable
        filterable
      >
        <ElOption
          v-for="option in providerOptions"
          :key="option.value"
          :value="option.value"
          :label="option.label"
        />
      </ElSelect>
    </FilterBar>
    <HubTable
      :rows="rows"
      :loading="catalog.loading"
      :failed="catalog.failed"
      :empty-text="t('models.list.empty')"
      row-key="id"
      @retry="catalog.reload"
    >
      <!-- @vue-generic {ModelOut} -->
      <ElTableColumn :label="t('models.list.columns.displayName')" min-width="160">
        <template #default="{ row }">
          <span class="models-view__name">{{ row.display_name }}</span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelOut} -->
      <ElTableColumn
        prop="model_name"
        :label="t('models.list.columns.modelName')"
        min-width="180"
        show-overflow-tooltip
      />
      <!-- @vue-generic {ModelOut} -->
      <ElTableColumn :label="t('models.list.columns.category')" width="110">
        <template #default="{ row }">
          {{ row.category ? t(`models.category.${row.category}`) : EMPTY_VALUE }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelOut} -->
      <ElTableColumn :label="t('models.list.columns.provider')" min-width="140">
        <template #default="{ row }">
          {{ providerLabel(providers, row.provider_id) || EMPTY_VALUE }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelOut} -->
      <ElTableColumn :label="t('models.list.columns.status')" width="100">
        <template #default="{ row }">
          <ResourceStatusTag :status="row.status" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelOut} -->
      <ElTableColumn
        v-if="canManage"
        :label="t('models.list.columns.actions')"
        width="110"
        fixed="right"
      >
        <template #default="{ row }">
          <ElButton link type="primary" :loading="testing.has(row.id)" @click="runTest(row)">
            {{ t('models.list.test') }}
          </ElButton>
        </template>
      </ElTableColumn>
      <template v-if="canManage && catalog.models.length === 0" #empty>
        <ElButton type="primary" :icon="Plus" @click="creating = true">
          {{ t('models.list.create') }}
        </ElButton>
      </template>
    </HubTable>
    <ModelCreateDialog
      v-if="canManage"
      v-model="creating"
      :providers="providers"
      :presets="presets"
      @created="onCreated"
    />
  </div>
</template>

<style scoped lang="scss">
.models-view {
  &__name {
    color: var(--ap-text-primary);
  }
}
</style>
