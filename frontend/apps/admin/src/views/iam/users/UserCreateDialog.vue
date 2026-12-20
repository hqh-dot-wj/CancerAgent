<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { Can } from '@agent-platform/auth';
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput } from 'element-plus';
import { computed, reactive, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { GroupOut } from '@/api/groups';
import { problemMessage } from '@/api/problem';
import { createUser, type UserOut } from '@/api/users';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import OnceSecretDialog from '@/components/common/OnceSecretDialog.vue';
import GroupTreeSelect from '@/components/iam/GroupTreeSelect.vue';
import { nameIssueText } from '@/components/iam/names';
import {
  createPayload,
  DISPLAY_NAME_MAX_LENGTH,
  EMAIL_MAX_LENGTH,
  emailInvalid,
  emptyCreateForm,
  maskUsername,
  USERNAME_MAX_LENGTH,
  USERNAME_MIN_LENGTH,
  usernameTooShort,
} from './userForm';

const USERNAME_TAKEN = 'USERNAME_TAKEN';

/** 新建用户：成功后关掉表单，用 OnceSecretDialog 展示只出现一次的初始密码 */
defineProps<{
  groups: GroupOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [user: UserOut];
}>();

function noErrors() {
  return { username: '', displayName: '', email: '' };
}

const { t } = useI18n();
const form = reactive(emptyCreateForm());
const errors = reactive(noErrors());
const formError = ref('');
const submitting = ref(false);
const secretVisible = ref(false);
const secret = ref('');
const created = shallowRef<UserOut>();

const username = computed({
  get: () => form.username,
  set: (value: string) => {
    form.username = maskUsername(value);
    errors.username = '';
  },
});
const filled = computed(() => form.username !== '' && form.displayName.trim() !== '');

function validate(): boolean {
  errors.username = usernameTooShort(form.username)
    ? t('users.form.tooShort', { min: USERNAME_MIN_LENGTH })
    : '';
  errors.displayName = nameIssueText(form.displayName);
  errors.email = emailInvalid(form.email) ? t('users.form.invalidEmail') : '';
  return Object.values(errors).every((error) => error === '');
}

/** 用户名重复挂在用户名下面，其余错误放表单底部 */
function showFailure(failure: unknown): void {
  if (problemCode(failure) === USERNAME_TAKEN) {
    errors.username = problemMessage(failure);
    return;
  }
  formError.value = problemMessage(failure);
}

async function submit(): Promise<void> {
  if (!filled.value || submitting.value || !validate()) {
    return;
  }
  submitting.value = true;
  formError.value = '';
  try {
    const result = await createUser(createPayload(form));
    created.value = result.user;
    secret.value = result.initial_password;
    visible.value = false;
    secretVisible.value = true;
    emit('created', result.user);
  } catch (failure) {
    showFailure(failure);
  } finally {
    submitting.value = false;
  }
}

function reset(): void {
  Object.assign(form, emptyCreateForm());
  Object.assign(errors, noErrors());
  formError.value = '';
}

function forgetSecret(): void {
  secret.value = '';
  created.value = undefined;
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('users.create')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('users.fields.username')" :error="errors.username" required>
        <ElInput
          v-model="username"
          name="username"
          autocomplete="off"
          spellcheck="false"
          :minlength="USERNAME_MIN_LENGTH"
          :maxlength="USERNAME_MAX_LENGTH"
        />
      </ElFormItem>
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
      <Can perm="iam.group.read">
        <ElFormItem :label="t('users.fields.groups')">
          <GroupTreeSelect v-model="form.groupIds" :groups="groups" multiple placeholder="" />
        </ElFormItem>
      </Can>
      <ElAlert v-if="formError" type="error" :title="formError" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!filled" @click="submit">
        {{ t('users.create') }}
      </ElButton>
    </template>
  </ElDialog>
  <OnceSecretDialog
    v-model="secretVisible"
    :title="t('users.secret.initialPassword')"
    :secret="secret"
    @closed="forgetSecret"
  >
    <template v-if="created">
      {{ t('users.secret.context', { name: created.display_name, username: created.username }) }}
    </template>
  </OnceSecretDialog>
</template>
