<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import {
  confirmMismatch,
  DEFAULT_PASSWORD_POLICY,
  type NewPasswordIssue,
  newPasswordIssue,
} from '@agent-platform/auth';
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { problemMessage } from '@/api/problem';
import PasswordField from '@/components/PasswordField.vue';
import { showNotice } from '@/composables/useNotice';
import { useSessionStore } from '@/stores/session';

defineOptions({ name: 'PasswordView' });

type Field = 'current' | 'next' | 'confirm';

const FIELDS: readonly Field[] = ['current', 'next', 'confirm'];
const ISSUE_KEYS: Readonly<Record<NewPasswordIssue, string>> = {
  tooShort: 'auth.passwordTooShort',
  unchanged: 'auth.passwordUnchanged',
};
/** 后端按字段给出原因的错误码：说明挂到对应输入框下 */
const FIELD_CODES: Readonly<Record<string, Field>> = {
  INVALID_CURRENT_PASSWORD: 'current',
  PASSWORD_POLICY_VIOLATION: 'next',
};

const { t } = useI18n();
const router = useRouter();
const session = useSessionStore();

const form = reactive<Record<Field, string>>({ current: '', next: '', confirm: '' });
const errors = reactive<Record<Field, string>>({ current: '', next: '', confirm: '' });
const formError = ref('');
const submitting = ref(false);

// 首次登录强制改密时没有取消入口
const forced = computed(() => session.mustChangePassword);
const username = computed(() => session.me?.user.username ?? '');
const policy = computed(() => session.me?.password_policy ?? DEFAULT_PASSWORD_POLICY);
const filled = computed(() => FIELDS.every((field) => form[field] !== ''));

function checkNext(): boolean {
  const issue = newPasswordIssue(form.next, form.current, policy.value);
  errors.next = issue ? t(ISSUE_KEYS[issue], { min: policy.value.min_length }) : '';
  return issue === null;
}

function checkConfirm(): boolean {
  errors.confirm = confirmMismatch(form.next, form.confirm) ? t('auth.passwordMismatch') : '';
  return errors.confirm === '';
}

function clearError(field: Field): void {
  errors[field] = '';
  formError.value = '';
}

function showFailure(failure: unknown): void {
  const message = problemMessage(failure);
  const code = problemCode(failure);
  const field = code ? FIELD_CODES[code] : undefined;
  if (field) {
    errors[field] = message;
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
    showNotice(t('auth.passwordChanged'));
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
  <div class="flex justify-center px-4 py-12">
    <form class="portal-card w-full max-w-md" novalidate @submit.prevent="submit">
      <h1 class="portal-card__title">{{ t('auth.changePassword') }}</h1>
      <!-- 让浏览器的密码管理器把新密码记到这个账号上 -->
      <input
        class="sr-only"
        type="text"
        name="username"
        autocomplete="username"
        :value="username"
        readonly
        tabindex="-1"
        aria-hidden="true"
      />
      <div class="flex flex-col gap-4">
        <PasswordField
          id="password-current"
          v-model="form.current"
          :label="t('auth.currentPassword')"
          autocomplete="current-password"
          :maxlength="policy.max_length"
          :error="errors.current"
          @input="clearError('current')"
        />
        <PasswordField
          id="password-next"
          v-model="form.next"
          :label="t('auth.newPassword')"
          autocomplete="new-password"
          :minlength="policy.min_length"
          :maxlength="policy.max_length"
          :error="errors.next"
          @input="clearError('next')"
          @blur="checkNext"
        />
        <PasswordField
          id="password-confirm"
          v-model="form.confirm"
          :label="t('auth.confirmPassword')"
          autocomplete="new-password"
          :maxlength="policy.max_length"
          :error="errors.confirm"
          @input="clearError('confirm')"
          @blur="checkConfirm"
        />
      </div>
      <div aria-live="assertive">
        <p v-if="formError" class="portal-error mt-4">{{ formError }}</p>
      </div>
      <div class="mt-6 flex justify-end gap-2">
        <button v-if="!forced" type="button" class="portal-button" @click="cancel">
          {{ t('common.cancel') }}
        </button>
        <button
          type="submit"
          class="portal-button portal-button--primary"
          :disabled="!filled || submitting"
          :aria-busy="submitting"
        >
          {{ t('auth.changePassword') }}
        </button>
      </div>
    </form>
  </div>
</template>
