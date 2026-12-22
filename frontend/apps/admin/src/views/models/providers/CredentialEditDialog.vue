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
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type CredentialOut, updateCredential } from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { hasChanges } from '../shared/patch';
import { credentialChanges, type CredentialEditForm, credentialFormFrom } from './providerEdit';
import { LABEL_MAX_LENGTH, PRIORITY_MAX, WEIGHT_MAX } from './providerForm';

defineOptions({ name: 'CredentialEditDialog' });

/** 编辑凭据的标签、优先级、权重；Key 本身用「换 Key」改。只提交改过的字段 */
const props = defineProps<{
  credential: CredentialOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [credential: CredentialOut];
}>();

const { t } = useI18n();
const form = ref<CredentialEditForm>(credentialFormFrom(props.credential));
const saving = ref(false);

const changes = computed(() => credentialChanges(props.credential, form.value));
const canSubmit = computed(() => form.value.label.trim() !== '' && hasChanges(changes.value));

watch(
  visible,
  (open) => {
    if (open) {
      form.value = credentialFormFrom(props.credential);
    }
  },
  { immediate: true },
);

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value) {
    return;
  }
  saving.value = true;
  try {
    const target = { providerId: props.credential.provider_id, credentialId: props.credential.id };
    const saved = await updateCredential(target, changes.value);
    ElMessage.success(t('models.toast.saved'));
    visible.value = false;
    emit('saved', saved);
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
    :title="t('models.providers.credentials.form.editTitle')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="credential-form" label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('models.providers.credentials.form.label')" required>
        <ElInput v-model="form.label" name="label" :maxlength="LABEL_MAX_LENGTH" />
      </ElFormItem>
      <ElFormItem :label="t('models.providers.credentials.form.prefix')">
        <ElInput :model-value="credential.secret_prefix" name="secret_prefix" disabled />
      </ElFormItem>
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
        {{ t('models.actions.save') }}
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
