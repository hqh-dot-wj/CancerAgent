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
import RouteEditDialog from './routes/RouteEditDialog.vue';
import RouteGrantDrawer from './routes/RouteGrantDrawer.vue';
import { useRouteActions } from './routes/useRouteActions';
import ActionConfirmDialog from './shared/ActionConfirmDialog.vue';
import HubTable from './shared/HubTable.vue';
import ResourceStatusTag from './shared/ResourceStatusTag.vue';
import { useDialogTarget } from './shared/useDialogTarget';

/**
 * 路由页（要 model.read）：用 @别名 引用，主模型失败时按顺序换备用模型，预算吃紧时降到经济模型。
 * 列表与模型名都取自模型目录，改完刷新目录，知识库里的「模型或路由」下拉也跟着更新。
 * 有 model.manage 时出现行操作：测试、编辑、授权（按路由 id，不是 @别名）、停用 / 启用、删除。
 */
defineOptions({ name: 'ModelRoutesView' });

const FALLBACK_SEPARATOR = ' → ';

const { t } = useI18n();
const { has } = useCan();
const catalog = provideModelCatalog();
const creating = ref(false);
const edit = useDialogTarget<ModelRouteOut>();
const granting = useDialogTarget<ModelRouteOut>();
const actions = useRouteActions({
  reload: () => catalog.reload(),
  modelLabel: (modelId) => catalog.targetLabel(modelId),
});
const { confirm } = actions;

const canManage = computed(() => has('model.manage'));

function modelLabel(modelId: string | null | undefined): string {
  return catalog.targetLabel(modelId) || EMPTY_VALUE;
}

function fallbackLabels(ids: ModelRouteOut['fallback_model_ids'] | undefined): string {
  if (!ids || ids.length === 0) {
    return EMPTY_VALUE;
  }
  return ids.map((id) => catalog.targetLabel(id)).join(FALLBACK_SEPARATOR);
}

function onChanged(): void {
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
      <ElTableColumn :label="t('models.routes.columns.alias')" min-width="150">
        <template #default="{ row }">
          <code class="routes-view__alias">{{ row.alias }}</code>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.category')" width="100">
        <template #default="{ row }">
          {{ row.category ? t(`models.category.${row.category}`) : EMPTY_VALUE }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.primary')" min-width="150">
        <template #default="{ row }">{{ modelLabel(row.primary_model_id) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.economy')" min-width="130">
        <template #default="{ row }">{{ modelLabel(row.economy_model_id) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.fallbacks')" min-width="200">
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
      <ElTableColumn
        :label="t('models.routes.columns.description')"
        min-width="160"
        show-overflow-tooltip
      >
        <template #default="{ row }">{{ row.description || EMPTY_VALUE }}</template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn :label="t('models.routes.columns.status')" width="90">
        <template #default="{ row }">
          <ResourceStatusTag :status="row.status" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ModelRouteOut} -->
      <ElTableColumn
        v-if="canManage"
        :label="t('models.routes.columns.actions')"
        width="250"
        fixed="right"
      >
        <template #default="{ row }">
          <div class="routes-view__actions">
            <ElButton
              link
              type="primary"
              :loading="actions.testing.has(row.id)"
              @click="actions.test(row)"
            >
              {{ t('models.actions.test') }}
            </ElButton>
            <ElButton link type="primary" @click="edit.show(row)">
              {{ t('models.actions.edit') }}
            </ElButton>
            <ElButton link type="primary" @click="granting.show(row)">
              {{ t('models.actions.grants') }}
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
      <template v-if="canManage" #empty>
        <ElButton type="primary" :icon="Plus" @click="creating = true">
          {{ t('models.routes.create') }}
        </ElButton>
      </template>
    </HubTable>
    <template v-if="canManage">
      <RouteCreateDialog v-model="creating" :models="catalog.models" @created="onChanged" />
      <RouteEditDialog
        v-if="edit.target"
        v-model="edit.open"
        :route="edit.target"
        :models="catalog.models"
        @saved="onChanged"
      />
      <RouteGrantDrawer v-if="granting.target" v-model="granting.open" :route="granting.target" />
      <ActionConfirmDialog v-model="confirm" />
    </template>
  </div>
</template>

<style scoped lang="scss">
.routes-view {
  &__alias {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 13px;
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
