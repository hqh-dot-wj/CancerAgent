<script setup lang="ts">
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink, RouterView, useRouter } from 'vue-router';
import { notice } from '@/composables/useNotice';
import { ROUTE_NAMES } from '@/router/routes';
import { useSessionStore } from '@/stores/session';

/** 登录后的页面框架：顶栏（应用名、当前用户、修改密码、退出登录）+ 内容区 */
defineOptions({ name: 'PortalLayout' });

const { t } = useI18n();
const router = useRouter();
const session = useSessionStore();
const loggingOut = ref(false);

const userName = computed(() => {
  const user = session.me?.user;
  return user?.display_name || user?.username || '';
});

async function logout(): Promise<void> {
  loggingOut.value = true;
  try {
    await session.logout();
    await router.replace({ name: ROUTE_NAMES.login });
  } finally {
    loggingOut.value = false;
  }
}
</script>

<template>
  <div class="flex min-h-full flex-col">
    <header class="portal-header flex h-14 items-center justify-between gap-4 px-4 sm:px-6">
      <RouterLink :to="{ name: ROUTE_NAMES.home }" class="portal-header__brand">
        {{ t('portal.title') }}
      </RouterLink>
      <nav class="flex shrink-0 items-center gap-3 sm:gap-4" :aria-label="t('portal.account')">
        <span class="portal-header__user">{{ userName }}</span>
        <RouterLink :to="{ name: ROUTE_NAMES.password }" class="portal-link">
          {{ t('auth.changePassword') }}
        </RouterLink>
        <button type="button" class="portal-link" :disabled="loggingOut" @click="logout">
          {{ t('auth.logout') }}
        </button>
      </nav>
    </header>
    <main class="flex-1">
      <RouterView />
    </main>
    <div class="portal-notice" aria-live="polite">
      <p v-if="notice" class="portal-notice__text">{{ notice }}</p>
    </div>
  </div>
</template>

<style scoped lang="scss">
.portal-header {
  background: var(--portal-surface);
  border-bottom: 1px solid var(--portal-border);

  &__brand {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 16px;
    font-weight: 600;
    color: var(--portal-text);
    white-space: nowrap;
    text-decoration: none;
    border-radius: 4px;

    &:focus-visible {
      outline: 2px solid var(--portal-primary);
      outline-offset: 2px;
    }
  }

  &__user {
    max-width: 12em;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 14px;
    white-space: nowrap;
  }
}

.portal-notice {
  position: fixed;
  top: 72px;
  left: 50%;
  z-index: 10;
  transform: translateX(-50%);

  &__text {
    padding: 8px 16px;
    margin: 0;
    font-size: 14px;
    color: #fff;
    background: var(--portal-text);
    border-radius: 8px;
    box-shadow: 0 8px 24px rgb(15 23 42 / 16%);
  }
}
</style>
