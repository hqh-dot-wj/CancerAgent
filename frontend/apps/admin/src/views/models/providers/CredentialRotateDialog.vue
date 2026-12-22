<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElMessage } from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type AuthType, type CredentialOut, rotateCredential } from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import CredentialFields from './CredentialFields.vue';
import { emptySecret, type SecretInput, secretValue } from './providerForm';

defineOptions({ name: 'CredentialRotateDialog' });

/**
 * 换 Key：输入框随供应商的鉴权方式变（百度 AIP 是两项）。保存后立即改用新 Key，
 * 状态回到正常、失败计数清零；后果写在弹窗里，就在保存按钮上方。
 */
const props = defineProps<{
  credential: CredentialOut;
  authType: AuthType;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  rotated: [credential: CredentialOut];
}>();

const { t } = useI18n();
const secret = reactive<SecretInput>(emptySecret());
const secretError = ref('');
const saving = ref(false);

const canSubmit = computed(() => secret.apiKey.trim() !== '');

watch(
  visible,
  (open) => {
    if (open) {
      Object.assign(secret, emptySecret());
      secretError.value = '';
    }
  },
  { immediate: true },
);

watch(
  () => [secret.apiKey, secret.secretKey],
  () => {
    secretError.value = '';
  },
);

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value) {
    return;
  }
  const apiKey = secretValue(props.authType, secret);
  if (!apiKey) {
    secretError.value = apiKey === undefined ? t('models.providers.form.secretPair') : '';
    return;
  }
  saving.value = true;
  try {
    const target = { providerId: props.credential.provider_id, credentialId: props.credential.id };
    const rotated = await rotateCredential(target, { api_key: apiKey });
    ElMessage.success(t('models.toast.rotated'));
    visible.value = false;
    emit('rotated', rotated);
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
    :title="t('models.providers.credentials.rotate.title', { label: credential.label })"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="rotate-form" label-position="top" @submit.prevent="submit">
      <CredentialFields
        v-model:api-key="secret.apiKey"
        v-model:secret-key="secret.secretKey"
        :auth-type="authType"
        :error="secretError"
        required
      />
      <p class="rotate-form__warning">{{ t('models.confirm.rotate') }}</p>
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :disabled="!canSubmit" :loading="saving" @click="submit">
        {{ t('models.actions.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.rotate-form {
  padding-top: 4px;

  &__warning {
    margin: 0;
    font-size: 13px;
    color: var(--el-color-warning);
  }
}
</style>
