<script setup lang="ts">
import {
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElInputNumber,
  ElMessage,
} from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { addCredential, type CredentialOut, type ProviderOut } from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import CredentialFields from './CredentialFields.vue';
import {
  credentialCreateInput,
  type CredentialForm,
  credentialFormOf,
  DEFAULT_CREDENTIAL_LABEL,
  LABEL_MAX_LENGTH,
  PRIORITY_MAX,
  secretValue,
  WEIGHT_MAX,
} from './providerForm';

defineOptions({ name: 'CredentialAddDialog' });

/** 给供应商追加一把凭据：输入框随供应商的鉴权方式变（百度 AIP 是两项） */
const props = defineProps<{
  provider: ProviderOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  added: [credential: CredentialOut];
}>();

const { t } = useI18n();
const form = reactive<CredentialForm>(credentialFormOf());
const secretError = ref('');
const saving = ref(false);

const canSubmit = computed(() => form.secret.apiKey.trim() !== '');

watch(
  visible,
  (open) => {
    if (open) {
      Object.assign(form, credentialFormOf());
      secretError.value = '';
    }
  },
  { immediate: true },
);

watch(
  () => [form.secret.apiKey, form.secret.secretKey],
  () => {
    secretError.value = '';
  },
);

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value) {
    return;
  }
  const body = credentialCreateInput(form, props.provider.auth_type);
  if (!body) {
    const incomplete = secretValue(props.provider.auth_type, form.secret) === undefined;
    secretError.value = incomplete ? t('models.providers.form.secretPair') : '';
    return;
  }
  saving.value = true;
  try {
    const credential = await addCredential(props.provider.id, body);
    ElMessage.success(t('models.providers.credentials.added'));
    visible.value = false;
    emit('added', credential);
  } catch (error) {
    showProblem(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('models.providers.credentials.form.title')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="credential-form" label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('models.providers.credentials.form.label')">
        <ElInput
          v-model="form.label"
          name="label"
          :placeholder="DEFAULT_CREDENTIAL_LABEL"
          :maxlength="LABEL_MAX_LENGTH"
        />
      </ElFormItem>
      <CredentialFields
        v-model:api-key="form.secret.apiKey"
        v-model:secret-key="form.secret.secretKey"
        :auth-type="provider.auth_type"
        :error="secretError"
        required
      />
      <div class="credential-form__row">
        <ElFormItem :label="t('models.providers.credentials.form.priority')">
          <ElInputNumber
            v-model="form.priority"
            name="priority"
            :min="0"
            :max="PRIORITY_MAX"
            :precision="0"
            :value-on-clear="0"
            controls-position="right"
          />
        </ElFormItem>
        <ElFormItem :label="t('models.providers.credentials.form.weight')">
          <ElInputNumber
            v-model="form.weight"
            name="weight"
            :min="1"
            :max="WEIGHT_MAX"
            :precision="0"
            :value-on-clear="1"
            controls-position="right"
          />
        </ElFormItem>
      </div>
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :disabled="!canSubmit" :loading="saving" @click="submit">
        {{ t('models.providers.credentials.form.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.credential-form {
  padding-top: 4px;

  &__row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0 12px;
  }
}
</style>
