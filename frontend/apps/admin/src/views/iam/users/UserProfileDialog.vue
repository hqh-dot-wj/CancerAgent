<script setup lang="ts">
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage } from '@/api/problem';
import { updateUser, type UserOut } from '@/api/users';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { nameIssueText } from '@/components/iam/names';
import {
  DISPLAY_NAME_MAX_LENGTH,
  EMAIL_MAX_LENGTH,
  emailInvalid,
  profileForm,
  profilePatch,
} from './userForm';

/** 编辑姓名和邮箱（PATCH，只带改了的字段）；自己的资料也能改 */
const props = defineProps<{
  user: UserOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [user: UserOut];
}>();

function noErrors() {
  return { displayName: '', email: '' };
}

const { t } = useI18n();
const form = reactive(profileForm(props.user));
const errors = reactive(noErrors());
const formError = ref('');
const saving = ref(false);

const filled = computed(() => form.displayName.trim() !== '');

watch(visible, (open) => {
  if (open) {
    Object.assign(form, profileForm(props.user));
    Object.assign(errors, noErrors());
    formError.value = '';
  }
});

function validate(): boolean {
  errors.displayName = nameIssueText(form.displayName);
  errors.email = emailInvalid(form.email) ? t('users.form.invalidEmail') : '';
  return errors.displayName === '' && errors.email === '';
}

async function submit(): Promise<void> {
  if (!filled.value || saving.value || !validate()) {
    return;
  }
  const patch = profilePatch(props.user, form);
  if (Object.keys(patch).length === 0) {
    visible.value = false;
    return;
  }
  saving.value = true;
  formError.value = '';
  try {
    emit('saved', await updateUser(props.user.id, patch));
    visible.value = false;
    ElMessage.success(t('users.toast.saved'));
  } catch (failure) {
    formError.value = problemMessage(failure);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('users.actions.editProfile')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('users.fields.displayName')" :error="errors.displayName" required>
        <ElInput
          v-model="form.displayName"
          name="display_name"
          autocomplete="off"
          :maxlength="DISPLAY_NAME_MAX_LENGTH"
          @input="errors.displayName = ''"
        />
      </ElFormItem>
      <ElFormItem :label="t('users.fields.email')" :error="errors.email">
        <ElInput
          v-model="form.email"
          name="email"
          type="email"
          autocomplete="off"
          :maxlength="EMAIL_MAX_LENGTH"
          @input="errors.email = ''"
        />
      </ElFormItem>
      <ElAlert v-if="formError" type="error" :title="formError" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="saving" :disabled="!filled" @click="submit">
        {{ t('users.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
