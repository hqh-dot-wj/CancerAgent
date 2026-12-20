<script setup lang="ts">
import { safeRedirect } from '@agent-platform/auth';
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { problemMessage } from '@/api/problem';
import { useSessionStore } from '@/stores/session';

defineOptions({ name: 'LoginView' });

const ERROR_ID = 'login-error';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const session = useSessionStore();

const form = reactive({ username: '', password: '' });
const submitting = ref(false);
const error = ref('');

const canSubmit = computed(
  () => form.username.trim() !== '' && form.password !== '' && !submitting.value,
);

async function submit(): Promise<void> {
  if (!canSubmit.value) {
    return;
  }
  submitting.value = true;
  error.value = '';
  try {
    await session.login({ username: form.username.trim(), password: form.password });
    // 待改密时守卫会改送到改密页
    await router.replace(safeRedirect(route.query.redirect, '/'));
  } catch (failure) {
    error.value = problemMessage(failure);
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <main class="flex min-h-full items-center justify-center px-4 py-12">
    <form class="portal-card w-full max-w-sm" novalidate @submit.prevent="submit">
      <h1 class="portal-card__title">{{ t('portal.title') }}</h1>
      <div class="flex flex-col gap-4">
        <input
          v-model="form.username"
          class="portal-input"
          type="text"
          name="username"
          autocomplete="username"
          :placeholder="t('auth.username')"
          :aria-label="t('auth.username')"
          :aria-invalid="error ? 'true' : undefined"
          :aria-describedby="error ? ERROR_ID : undefined"
        />
        <input
          v-model="form.password"
          class="portal-input"
          type="password"
          name="password"
          autocomplete="current-password"
          :placeholder="t('auth.password')"
          :aria-label="t('auth.password')"
          :aria-invalid="error ? 'true' : undefined"
          :aria-describedby="error ? ERROR_ID : undefined"
        />
      </div>
      <div aria-live="assertive">
        <p v-if="error" :id="ERROR_ID" class="portal-error mt-3">{{ error }}</p>
      </div>
      <button
        type="submit"
        class="portal-button portal-button--primary mt-6 w-full"
        :disabled="!canSubmit"
        :aria-busy="submitting"
      >
        {{ t('auth.login') }}
      </button>
    </form>
  </main>
</template>
