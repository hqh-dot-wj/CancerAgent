<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { EMPTY_VALUE } from '@agent-platform/shared';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElTableColumn } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ModelRouteOut } from '@/api/modelHub';
import PageHeader from '@/components/common/PageHeader.vue';
import { provideModelCatalog } from '@/components/model';
import RouteCreateDialog from './routes/RouteCreateDialog.vue';
import HubTable from './shared/HubTable.vue';
import ResourceStatusTag from './shared/ResourceStatusTag.vue';

/**
 * 路由页（要 model.read）：用 @别名 引用，主模型失败时按顺序换备用模型。
 * 列表与模型名都取自模型目录，新建后刷新目录，知识库里的「模型或路由」下拉也跟着更新。
 */
defineOptions({ name: 'ModelRoutesView' });

const FALLBACK_SEPARATOR = ' → ';

const { t } = useI18n();
const { has } = useCan();
const catalog = provideModelCatalog();
const creating = ref(false);

const canManage = computed(() => has('model.manage'));

function modelLabel(modelId: ModelRouteOut['primary_model_id'] | undefined): string {
  return catalog.targetLabel(modelId) || EMPTY_VALUE;
}

function fallbackLabels(ids: ModelRouteOut['fallback_model_ids'] | undefined): string {
  if (!ids || ids.length === 0) {
    return EMPTY_VALUE;
  }
  return ids.map((id) => catalog.targetLabel(id)).join(FALLBACK_SEPARATOR);
}

function onCreated(): void {
  void catalog.reload();
}
</script>

<template>
  <div class="routes-view">
    <PageHeader :title="t('menus.modelRoutes')">
      <template #actions>
        <Can perm="model.manage">
          <ElButton type="primary" :icon="Plus" @click="creating = true">
            {{ t('models.routes.create') }}
          </ElButton>
        </Can>
      </template>
    </PageHeader>
    <HubTable
      :rows="catalog.routes"
      :loading="catalog.loading"
      :failed="catalog.failed"
      :empty-text="t('models.routes.empty')"
      row-key="id"
      @retry="catalog.reload"
    >
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.alias')" min-width="160">
        <template #default="{ row }">
          <code class="routes-view__alias">{{ row.alias }}</code>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.category')" width="110">
        <template #default="{ row }">
          {{ row.category ? t(`models.category.${row.category}`) : EMPTY_VALUE }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.primary')" min-width="160">
        <template #default="{ row }">{{ modelLabel(row.primary_model_id) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.fallbacks')" min-width="220">
        <template #default="{ row }">{{ fallbackLabels(row.fallback_model_ids) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.residency')" width="100">
        <template #default="{ row }">
          {{
            row.max_data_residency ? t(`models.residency.${row.max_data_residency}`) : EMPTY_VALUE
          }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.status')" width="100">
        <template #default="{ row }">
          <ResourceStatusTag :status="row.status" />
        </template>
      </ElTableColumn>
      <template v-if="canManage" #empty>
        <ElButton type="primary" :icon="Plus" @click="creating = true">
          {{ t('models.routes.create') }}
        </ElButton>
      </template>
    </HubTable>
    <RouteCreateDialog
      v-if="canManage"
      v-model="creating"
      :models="catalog.models"
      @created="onCreated"
    />
  </div>
</template>

<style scoped lang="scss">
.routes-view {
  &__alias {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 13px;
    color: var(--ap-text-primary);
  }
}
</style>
