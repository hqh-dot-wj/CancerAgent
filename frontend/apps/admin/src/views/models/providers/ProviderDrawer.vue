<script setup lang="ts">
import { Can } from '@agent-platform/auth';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElDrawer } from 'element-plus';
import { computed, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { CredentialOut, EndpointOut, ProviderOut } from '@/api/modelHub';
import { useModelCatalog } from '@/components/model';
import ActionConfirmDialog from '../shared/ActionConfirmDialog.vue';
import type { ConfirmRequest } from '../shared/confirmRequest';
import ResourceStatusTag from '../shared/ResourceStatusTag.vue';
import { useDialogTarget } from '../shared/useDialogTarget';
import CredentialAddDialog from './CredentialAddDialog.vue';
import CredentialEditDialog from './CredentialEditDialog.vue';
import CredentialRotateDialog from './CredentialRotateDialog.vue';
import CredentialTable from './CredentialTable.vue';
import EndpointAddDialog from './EndpointAddDialog.vue';
import EndpointEditDialog from './EndpointEditDialog.vue';
import EndpointTable from './EndpointTable.vue';
import ProviderConfig from './ProviderConfig.vue';
import { isSelfHosted, needsSecret } from './providerForm';
import { useCredentialActions } from './useCredentialActions';
import { useEndpointActions } from './useEndpointActions';

defineOptions({ name: 'ProviderDrawer' });

/**
 * 供应商详情：配置（只读）；凭据表与「添加凭据」（鉴权方式要填 Key 时）；
 * 自建供应商另有节点表与「添加节点」。凭据、节点的行操作都在这里，
 * 改完 emit changed，由页面重新拉列表。凭据测试从模型目录里取这个供应商的模型。
 */
const props = defineProps<{
  provider: ProviderOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const catalog = useModelCatalog();
const credentialOpen = ref(false);
const endpointOpen = ref(false);
const confirm = shallowRef<ConfirmRequest>();
const credentialEdit = useDialogTarget<CredentialOut>();
const credentialRotate = useDialogTarget<CredentialOut>();
const endpointEdit = useDialogTarget<EndpointOut>();

const options = { provider: () => props.provider, changed: () => emit('changed'), confirm };
const credentials = useCredentialActions(options);
const endpoints = useEndpointActions(options);

const selfHosted = computed(() => isSelfHosted(props.provider));
const takesCredentials = computed(() => needsSecret(props.provider.auth_type));
const models = computed(() =>
  catalog.models.filter((model) => model.provider_id === props.provider.id),
);
</script>

<template>
  <ElDrawer v-model="visible" size="880px" append-to-body>
    <template #header="{ titleId }">
      <div class="provider-drawer__head">
        <h2 :id="titleId" class="provider-drawer__name">{{ provider.name }}</h2>
        <ResourceStatusTag :status="provider.status" />
      </div>
    </template>
    <section class="provider-drawer__section">
      <div class="provider-drawer__bar">
        <h3 class="provider-drawer__title">{{ t('models.providers.config.title') }}</h3>
      </div>
      <ProviderConfig :provider="provider" />
    </section>
    <section class="provider-drawer__section">
      <div class="provider-drawer__bar">
        <h3 class="provider-drawer__title">{{ t('models.providers.credentials.title') }}</h3>
        <Can v-if="takesCredentials" perm="model.manage">
          <ElButton size="small" :icon="Plus" @click="credentialOpen = true">
            {{ t('models.providers.credentials.add') }}
          </ElButton>
        </Can>
      </div>
      <CredentialTable
        class="provider-drawer__credentials"
        :credentials="provider.credentials"
        :models="models"
        :testing="credentials.testing"
        :toggling="credentials.toggling"
        @edit="credentialEdit.show"
        @test="credentials.test"
        @rotate="credentialRotate.show"
        @toggle="credentials.toggle"
        @remove="credentials.remove"
      />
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
      <EndpointTable
        class="provider-drawer__endpoints"
        :endpoints="provider.endpoints"
        :checking="endpoints.checking"
        :toggling="endpoints.toggling"
        @edit="endpointEdit.show"
        @check="endpoints.check"
        @toggle="endpoints.toggle"
        @remove="endpoints.remove"
      />
    </section>
    <template v-if="takesCredentials">
      <CredentialAddDialog v-model="credentialOpen" :provider="provider" @added="emit('changed')" />
      <CredentialRotateDialog
        v-if="credentialRotate.target"
        v-model="credentialRotate.open"
        :credential="credentialRotate.target"
        :auth-type="provider.auth_type"
        @rotated="emit('changed')"
      />
    </template>
    <CredentialEditDialog
      v-if="credentialEdit.target"
      v-model="credentialEdit.open"
      :credential="credentialEdit.target"
      @saved="emit('changed')"
    />
    <template v-if="selfHosted">
      <EndpointAddDialog v-model="endpointOpen" :provider="provider" @added="emit('changed')" />
      <EndpointEditDialog
        v-if="endpointEdit.target"
        v-model="endpointEdit.open"
        :endpoint="endpointEdit.target"
        @saved="emit('changed')"
      />
    </template>
    <ActionConfirmDialog v-model="confirm" />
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
    min-height: 24px;
    margin-bottom: 8px;
  }

  &__title {
    margin: 0;
    font-size: 14px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }
}
</style>
