<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { EMPTY_VALUE } from '@agent-platform/shared';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElTableColumn } from 'element-plus';
import { computed, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  listPresets,
  listProviders,
  type ProviderOut,
  type ProviderPresetOut,
} from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import PageHeader from '@/components/common/PageHeader.vue';
import { provideModelCatalog } from '@/components/model';
import { useLatestLoad } from '@/composables/useLatestLoad';
import ProviderCreateDialog from './providers/ProviderCreateDialog.vue';
import ProviderDrawer from './providers/ProviderDrawer.vue';
import ProviderEditDialog from './providers/ProviderEditDialog.vue';
import { useProviderActions } from './providers/useProviderActions';
import ActionConfirmDialog from './shared/ActionConfirmDialog.vue';
import CredentialStatusTag from './shared/CredentialStatusTag.vue';
import HubTable from './shared/HubTable.vue';
import ResourceStatusTag from './shared/ResourceStatusTag.vue';
import { useDialogTarget } from './shared/useDialogTarget';

/**
 * 供应商页（要 model.manage：列表含凭据前缀和内网节点地址）。
 * 行操作：编辑、停用 / 启用、删除；点行打开详情抽屉，在里面管理凭据、节点。预设只取一次。
 * 模型目录给抽屉里的凭据测试选模型用。
 */
defineOptions({ name: 'ModelProvidersView' });

const { t } = useI18n();
const { has } = useCan();
provideModelCatalog();
const providers = shallowRef<ProviderOut[]>([]);
const presets = shallowRef<ProviderPresetOut[]>([]);
// 首次加载失败由空态显示「加载失败」；已有数据时提示，列表保持原样
const load = useLatestLoad({
  onError: (error) => {
    if (providers.value.length > 0) {
      showProblem(error);
    }
  },
});
const creating = ref(false);
const drawerOpen = ref(false);
const openedId = ref('');
const edit = useDialogTarget<ProviderOut>();
const actions = useProviderActions(() => reload());
const { confirm } = actions;

const canManage = computed(() => has('model.manage'));
const opened = computed(() => providers.value.find((item) => item.id === openedId.value));

function presetName(key: string | undefined): string {
  if (!key) {
    return EMPTY_VALUE;
  }
  return presets.value.find((preset) => preset.key === key)?.display_name ?? key;
}

function reload(): Promise<void> {
  if (!canManage.value) {
    return Promise.resolve();
  }
  const cached = presets.value.length > 0 ? presets.value : undefined;
  return load.run(
    (signal) => Promise.all([listProviders(signal), cached ?? listPresets(signal)]),
    ([nextProviders, nextPresets]) => {
      providers.value = nextProviders;
      presets.value = nextPresets;
    },
  );
}

function openDrawer(provider: ProviderOut): void {
  openedId.value = provider.id;
  drawerOpen.value = true;
}

void reload();
</script>

<template>
  <div class="providers-view">
    <PageHeader :title="t('menus.providers')">
      <template #actions>
        <Can perm="model.manage">
          <ElButton type="primary" :icon="Plus" @click="creating = true">
            {{ t('models.providers.create') }}
          </ElButton>
        </Can>
      </template>
    </PageHeader>
    <HubTable
      class="providers-view__table"
      :rows="providers"
      :loading="load.loading"
      :failed="load.failed"
      :empty-text="t('models.providers.empty')"
      row-key="id"
      @retry="reload"
      @row-click="openDrawer"
    >
      <!-- @vue-generic {ProviderOut} -->
      <ElTableColumn :label="t('models.providers.columns.name')" min-width="160">
        <template #default="{ row }">
          <span class="providers-view__name">{{ row.name }}</span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ProviderOut} -->
      <ElTableColumn :label="t('models.providers.columns.preset')" min-width="200">
        <template #default="{ row }">{{ presetName(row.preset_key) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {ProviderOut} -->
      <ElTableColumn :label="t('models.providers.columns.hosting')" width="110">
        <template #default="{ row }">
          {{ row.hosting_type ? t(`models.hosting.${row.hosting_type}`) : EMPTY_VALUE }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ProviderOut} -->
      <ElTableColumn :label="t('models.providers.columns.residency')" width="90">
        <template #default="{ row }">
          {{ row.data_residency ? t(`models.residency.${row.data_residency}`) : EMPTY_VALUE }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ProviderOut} -->
      <ElTableColumn :label="t('models.providers.columns.credentials')" min-width="180">
        <template #default="{ row }">
          <span v-if="row.credentials?.length" class="providers-view__credentials">
            <CredentialStatusTag
              v-for="credential in row.credentials"
              :key="credential.id"
              :status="credential.status"
              :cooldown-until="credential.cooldown_until"
            />
          </span>
          <template v-else>{{ EMPTY_VALUE }}</template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ProviderOut} -->
      <ElTableColumn :label="t('models.providers.columns.status')" width="100">
        <template #default="{ row }">
          <ResourceStatusTag :status="row.status" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ProviderOut} -->
      <ElTableColumn
        v-if="canManage"
        :label="t('models.providers.columns.actions')"
        width="160"
        fixed="right"
      >
        <template #default="{ row }">
          <div class="providers-view__actions" @click.stop>
            <ElButton link type="primary" @click="edit.show(row)">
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
      <template v-if="canManage" #empty>
        <ElButton type="primary" :icon="Plus" @click="creating = true">
          {{ t('models.providers.create') }}
        </ElButton>
      </template>
    </HubTable>
    <template v-if="canManage">
      <ProviderCreateDialog v-model="creating" :presets="presets" @created="reload" />
      <ProviderEditDialog
        v-if="edit.target"
        v-model="edit.open"
        :provider="edit.target"
        :presets="presets"
        @saved="reload"
      />
      <ProviderDrawer v-if="opened" v-model="drawerOpen" :provider="opened" @changed="reload" />
      <ActionConfirmDialog v-model="confirm" />
    </template>
  </div>
</template>

<style scoped lang="scss">
.providers-view {
  &__table :deep(.el-table__row) {
    cursor: pointer;
  }

  &__name {
    color: var(--ap-text-primary);
  }

  &__credentials {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 4px;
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
