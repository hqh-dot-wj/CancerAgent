<script setup lang="ts">
import { Can } from '@agent-platform/auth';
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElDrawer, ElTable, ElTableColumn } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ProviderOut } from '@/api/modelHub';
import CredentialStatusTag from '../shared/CredentialStatusTag.vue';
import ResourceStatusTag from '../shared/ResourceStatusTag.vue';
import CredentialAddDialog from './CredentialAddDialog.vue';
import EndpointAddDialog from './EndpointAddDialog.vue';
import { isSelfHosted, needsSecret } from './providerForm';

defineOptions({ name: 'ProviderDrawer' });

/**
 * 供应商详情：凭据表（只有前缀，后端也只返回前缀）与「添加凭据」；
 * 自建供应商另有节点表与「添加节点」。添加成功后 emit changed，由页面重新拉列表。
 */
const props = defineProps<{
  provider: ProviderOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const credentialOpen = ref(false);
const endpointOpen = ref(false);

const selfHosted = computed(() => isSelfHosted(props.provider));
const takesCredentials = computed(() => needsSecret(props.provider.auth_type));
</script>

<template>
  <ElDrawer v-model="visible" size="720px" append-to-body>
    <template #header="{ titleId }">
      <div class="provider-drawer__head">
        <h2 :id="titleId" class="provider-drawer__name">{{ provider.name }}</h2>
        <ResourceStatusTag :status="provider.status" />
      </div>
    </template>
    <section class="provider-drawer__section">
      <div class="provider-drawer__bar">
        <h3 class="provider-drawer__title">{{ t('models.providers.credentials.title') }}</h3>
        <Can v-if="takesCredentials" perm="model.manage">
          <ElButton size="small" :icon="Plus" @click="credentialOpen = true">
            {{ t('models.providers.credentials.add') }}
          </ElButton>
        </Can>
      </div>
      <ElTable
        class="provider-drawer__credentials"
        :data="provider.credentials"
        row-key="id"
        :empty-text="t('models.providers.credentials.empty')"
      >
        <ElTableColumn
          prop="label"
          :label="t('models.providers.credentials.columns.label')"
          min-width="120"
        />
        <ElTableColumn :label="t('models.providers.credentials.columns.prefix')" min-width="140">
          <template #default="{ row }">
            <code class="provider-drawer__prefix">{{ row.secret_prefix }}</code>
          </template>
        </ElTableColumn>
        <ElTableColumn
          prop="priority"
          :label="t('models.providers.credentials.columns.priority')"
          width="90"
        />
        <ElTableColumn
          prop="weight"
          :label="t('models.providers.credentials.columns.weight')"
          width="80"
        />
        <ElTableColumn :label="t('models.providers.credentials.columns.status')" width="110">
          <template #default="{ row }">
            <CredentialStatusTag :status="row.status" />
          </template>
        </ElTableColumn>
        <ElTableColumn :label="t('models.providers.credentials.columns.cooldownUntil')" width="170">
          <template #default="{ row }">
            {{ row.cooldown_until ? formatDateTime(row.cooldown_until) : EMPTY_VALUE }}
          </template>
        </ElTableColumn>
      </ElTable>
    </section>
    <section v-if="selfHosted" class="provider-drawer__section">
      <div class="provider-drawer__bar">
        <h3 class="provider-drawer__title">{{ t('models.providers.endpoints.title') }}</h3>
        <Can perm="model.manage">
          <ElButton size="small" :icon="Plus" @click="endpointOpen = true">
            {{ t('models.providers.endpoints.add') }}
          </ElButton>
        </Can>
      </div>
      <ElTable
        class="provider-drawer__endpoints"
        :data="provider.endpoints"
        row-key="id"
        :empty-text="t('models.providers.endpoints.empty')"
      >
        <ElTableColumn
          prop="name"
          :label="t('models.providers.endpoints.columns.name')"
          min-width="120"
        />
        <ElTableColumn
          prop="base_url"
          :label="t('models.providers.endpoints.columns.baseUrl')"
          min-width="200"
          show-overflow-tooltip
        />
        <ElTableColumn
          prop="max_concurrency"
          :label="t('models.providers.endpoints.columns.maxConcurrency')"
          width="100"
        />
        <ElTableColumn
          prop="weight"
          :label="t('models.providers.endpoints.columns.weight')"
          width="80"
        />
        <ElTableColumn :label="t('models.providers.endpoints.columns.status')" width="100">
          <template #default="{ row }">
            <ResourceStatusTag :status="row.status" />
          </template>
        </ElTableColumn>
      </ElTable>
    </section>
    <CredentialAddDialog
      v-if="takesCredentials"
      v-model="credentialOpen"
      :provider="provider"
      @added="emit('changed')"
    />
    <EndpointAddDialog
      v-if="selfHosted"
      v-model="endpointOpen"
      :provider="provider"
      @added="emit('changed')"
    />
  </ElDrawer>
</template>

<style scoped lang="scss">
.provider-drawer {
  &__head {
    display: flex;
    gap: 8px;
    align-items: center;
  }

  &__name {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__section + &__section {
    margin-top: 24px;
  }

  &__bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 8px;
  }

  &__title {
    margin: 0;
    font-size: 14px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__prefix {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }
}
</style>
