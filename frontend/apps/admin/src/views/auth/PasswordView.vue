<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { confirmMismatch, DEFAULT_PASSWORD_POLICY, newPasswordIssue } from '@agent-platform/auth';
import { ElAlert, ElButton, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { problemMessage } from '@/api/problem';
import { useSignOut } from '@/composables/useSignOut';
import CenteredLayout from '@/layouts/CenteredLayout.vue';
import { useSessionStore } from '@/stores/session';

defineOptions({ name: 'PasswordView' });

type Field = 'current' | 'next' | 'confirm';

const { t } = useI18n();
const router = useRouter();
const session = useSessionStore();
const signOut = useSignOut();

const form = reactive<Record<Field, string>>({ current: '', next: '', confirm: '' });
const errors = reactive<Record<Field, string>>({ current: '', next: '', confirm: '' });
const formError = ref('');
const submitting = ref(false);

// 首次登录强制改密时没有取消入口，只能改密或退出登录
const forced = computed(() => session.mustChangePassword);
const username = computed(() => session.me?.user.username ?? '');
const policy = computed(() => session.me?.password_policy ?? DEFAULT_PASSWORD_POLICY);
const minLength = computed(() => policy.value.min_length);
const maxLength = computed(() => policy.value.max_length);
const filled = computed(() => Boolean(form.current && form.next && form.confirm));

/** 新密码的前端检查与前台共用 auth 包的规则；其余原因（弱密码表等）由后端给出 */
function checkNext(): boolean {
  const issue = newPasswordIssue(form.next, form.current, policy.value);
  if (issue === 'tooShort') {
    errors.next = t('auth.passwordTooShort', { min: minLength.value });
  } else {
    errors.next = issue === 'unchanged' ? t('auth.passwordUnchanged') : '';
  }
  return errors.next === '';
}

function checkConfirm(): boolean {
  errors.confirm = confirmMismatch(form.next, form.confirm) ? t('auth.passwordMismatch') : '';
  return errors.confirm === '';
}

function clearError(field: Field): void {
  errors[field] = '';
  formError.value = '';
}

/** 当前密码错、违反策略时把后端的说明挂到对应输入框下；其他错误放表单顶部 */
function showFailure(failure: unknown): void {
  const message = problemMessage(failure);
  const code = problemCode(failure);
  if (code === 'INVALID_CURRENT_PASSWORD') {
    errors.current = message;
  } else if (code === 'PASSWORD_POLICY_VIOLATION') {
    errors.next = message;
  } else {
    formError.value = message;
  }
}

async function submit(): Promise<void> {
  const valid = [checkNext(), checkConfirm()].every(Boolean);
  if (!filled.value || !valid || submitting.value) {
    return;
  }
  submitting.value = true;
  formError.value = '';
  try {
    await session.changePassword({ current_password: form.current, new_password: form.next });
    ElMessage.success(t('auth.passwordChanged'));
    await router.replace('/');
  } catch (failure) {
    showFailure(failure);
  } finally {
    submitting.value = false;
  }
}

function cancel(): void {
  if (window.history.state?.back) {
    router.back();
  } else {
    void router.replace('/');
  }
}
</script>

<template>
  <CenteredLayout>
    <h1 class="password__title">{{ t('auth.changePassword') }}</h1>
    <ElForm label-position="top" @submit.prevent="submit">
      <!-- 让浏览器的密码管理器把新密码记到这个账号上 -->
      <input
        class="password__username"
        type="text"
        name="username"
        autocomplete="username"
        :value="username"
        readonly
        tabindex="-1"
        aria-hidden="true"
      />
      <ElFormItem :label="t('auth.currentPassword')" :error="errors.current">
        <ElInput
          v-model="form.current"
          type="password"
          autocomplete="current-password"
          show-password
          :maxlength="maxLength"
          @input="clearError('current')"
        />
      </ElFormItem>
      <ElFormItem :label="t('auth.newPassword')" :error="errors.next">
        <ElInput
          v-model="form.next"
          type="password"
          autocomplete="new-password"
          show-password
          :minlength="minLength"
          :maxlength="maxLength"
          @input="clearError('next')"
          @blur="checkNext"
        />
      </ElFormItem>
      <ElFormItem :label="t('auth.confirmPassword')" :error="errors.confirm">
        <ElInput
          v-model="form.confirm"
          type="password"
          autocomplete="new-password"
          show-password
          :maxlength="maxLength"
          @input="clearError('confirm')"
          @blur="checkConfirm"
        />
      </ElFormItem>
      <ElAlert
        v-if="formError"
        class="password__error"
        type="error"
        :title="formError"
        :closable="false"
        show-icon
      />
      <div class="password__actions">
        <ElButton v-if="forced" @click="signOut">{{ t('auth.logout') }}</ElButton>
        <ElButton v-else @click="cancel">{{ t('common.cancel') }}</ElButton>
        <ElButton type="primary" native-type="submit" :loading="submitting" :disabled="!filled">
          {{ t('auth.changePassword') }}
        </ElButton>
      </div>
    </ElForm>
  </CenteredLayout>
</template>

<style scoped lang="scss">
.password {
  &__title {
    margin: 0 0 24px;
    font-size: 20px;
    font-weight: 600;
    color: var(--ap-text-primary);
    text-align: center;
  }

  &__username {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    white-space: nowrap;
    clip-path: inset(50%);
  }

  &__error {
    margin-bottom: 16px;
  }

  &__actions {
    display: flex;
    gap: 8px;
    justify-content: flex-end;
  }
}
</style>
