<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { EMPTY_VALUE } from '@agent-platform/shared';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElOption, ElSelect, ElTableColumn } from 'element-plus';
import { computed, reactive, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  listPresets,
  listProviders,
  type ModelOut,
  type ProviderOut,
  type ProviderPresetOut,
} from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import FilterBar from '@/components/common/FilterBar.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { provideModelCatalog } from '@/components/model';
import { useLatestLoad } from '@/composables/useLatestLoad';
import ModelCreateDialog from './list/ModelCreateDialog.vue';
import ModelDrawer from './list/ModelDrawer.vue';
import ModelEditDialog from './list/ModelEditDialog.vue';
import {
  filterModels,
  type ModelFilters,
  modelProviderLabel,
  providerChoices,
} from './list/modelForm';
import { useModelActions } from './list/useModelActions';
import { callsText, costText, useModelUsage7d, WINDOW_DAYS } from './list/useModelUsage7d';
import ActionConfirmDialog from './shared/ActionConfirmDialog.vue';
import HubTable from './shared/HubTable.vue';
import { MODEL_CATEGORIES } from './shared/options';
import ResourceStatusTag from './shared/ResourceStatusTag.vue';

/**
 * 模型页（要 model.read）：按类别、供应商在前端过滤，点行打开只读的详情抽屉。
 * 近 7 天调用、费用一次请求按模型分组再合并。有 model.manage 时另取供应商与预设
 * （新建、编辑弹窗用），并出现行操作：测试连通、编辑、停用 / 启用、删除。
 */
defineOptions({ name: 'ModelListView' });

const { t } = useI18n();
const { has } = useCan();
const catalog = provideModelCatalog();
const usage = useModelUsage7d();
const actions = useModelActions(() => catalog.reload());
const { confirm } = actions;
const providers = shallowRef<ProviderOut[]>([]);
const presets = shallowRef<ProviderPresetOut[]>([]);
const references = useLatestLoad({ onError: showProblem });
const filters = reactive<ModelFilters>({ category: '', providerId: '' });
const creating = ref(false);
const editOpen = ref(false);
const editing = shallowRef<ModelOut>();
const drawerOpen = ref(false);
const openedId = ref('');

const canManage = computed(() => has('model.manage'));
const rows = computed(() => filterModels(catalog.models, filters));
const providerOptions = computed(() => providerChoices(catalog.models, providers.value));
const opened = computed(() => catalog.models.find((item) => item.id === openedId.value));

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

function openDrawer(model: ModelOut): void {
  openedId.value = model.id;
  drawerOpen.value = true;
}

function openEdit(model: ModelOut): void {
  editing.value = model;
  editOpen.value = true;
}

function onChanged(): void {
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
      class="models-view__table"
      :rows="rows"
      :loading="catalog.loading"
      :failed="catalog.failed"
      :empty-text="t('models.list.empty')"
      row-key="id"
      @retry="catalog.reload"
      @row-click="openDrawer"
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
          {{ modelProviderLabel(providers, row) || EMPTY_VALUE }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelOut} -->
      <ElTableColumn
        :label="t('models.list.columns.calls7d', { days: WINDOW_DAYS })"
        width="120"
        align="right"
      >
        <template #default="{ row }">
          <span class="models-view__calls">{{ callsText(usage.usageOf(row.id)) }}</span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelOut} -->
      <ElTableColumn
        :label="t('models.list.columns.cost7d', { days: WINDOW_DAYS })"
        width="140"
        align="right"
      >
        <template #default="{ row }">
          <span class="models-view__cost">{{ costText(usage.usageOf(row.id)) }}</span>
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
        width="230"
        fixed="right"
      >
        <template #default="{ row }">
          <div class="models-view__actions" @click.stop>
            <ElButton
              link
              type="primary"
              :loading="actions.testing.has(row.id)"
              @click="actions.test(row)"
            >
              {{ t('models.list.test') }}
            </ElButton>
            <ElButton link type="primary" @click="openEdit(row)">
              {{ t('models.actions.edit') }}
            </ElButton>
            <ElButton
              link
              type="primary"
              :loading="actions.toggling.has(row.id)"
              @click="actions.toggle(row)"
            >
              {{
                t(row.status === 'disabled' ? 'models.actions.enable' : 'models.actions.disable')
              }}
            </ElButton>
            <ElButton link type="danger" @click="actions.remove(row)">
              {{ t('models.actions.delete') }}
            </ElButton>
          </div>
        </template>
      </ElTableColumn>
      <template v-if="canManage && catalog.models.length === 0" #empty>
        <ElButton type="primary" :icon="Plus" @click="creating = true">
          {{ t('models.list.create') }}
        </ElButton>
      </template>
    </HubTable>
    <template v-if="canManage">
      <ModelCreateDialog
        v-model="creating"
        :providers="providers"
        :presets="presets"
        :models="catalog.models"
        @created="onChanged"
      />
      <ModelEditDialog
        v-if="editing"
        v-model="editOpen"
        :model="editing"
        :providers="providers"
        :presets="presets"
        :models="catalog.models"
        @saved="onChanged"
      />
      <ActionConfirmDialog v-model="confirm" />
    </template>
    <ModelDrawer
      v-if="opened"
      v-model="drawerOpen"
      :model="opened"
      :providers="providers"
      :usage="usage.usageOf(opened.id)"
      :last-test="actions.lastTests.get(opened.id)"
    />
  </div>
</template>

<style scoped lang="scss">
.models-view {
  &__table :deep(.el-table__row) {
    cursor: pointer;
  }

  &__name {
    color: var(--ap-text-primary);
  }

  &__actions {
    display: inline-flex;
    gap: 12px;
    align-items: center;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
