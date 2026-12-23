<script setup lang="ts">
import { ArrowDown } from '@element-plus/icons-vue';
import { ElDropdown, ElDropdownItem, ElDropdownMenu, ElIcon } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { useSignOut } from '@/composables/useSignOut';
import { ROUTE_NAMES } from '@/router/routes';
import { useSessionStore } from '@/stores/session';

/** 顶部栏右侧：当前登录的人，下拉里是账号设置和退出 */
const { t } = useI18n();
const router = useRouter();
const session = useSessionStore();
const signOut = useSignOut();
const displayName = computed(() => session.me?.display_name ?? '');

function onCommand(command: string): void {
  if (command === 'account') {
    void router.push({ name: ROUTE_NAMES.account });
  } else {
    void signOut();
  }
}
</script>

<template>
  <ElDropdown trigger="click" @command="onCommand">
    <button type="button" class="user-menu">
      <span class="user-menu__name">{{ displayName }}</span>
      <ElIcon><ArrowDown /></ElIcon>
    </button>
    <template #dropdown>
      <ElDropdownMenu>
        <ElDropdownItem command="account">{{ t('account.title') }}</ElDropdownItem>
        <ElDropdownItem command="logout" divided>{{ t('auth.logout') }}</ElDropdownItem>
      </ElDropdownMenu>
    </template>
  </ElDropdown>
</template>

<style scoped lang="scss">
.user-menu {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  height: 32px;
  padding: 0 8px;
  font: inherit;
  color: var(--ap-text-primary);
  cursor: pointer;
  background: none;
  border: none;
  border-radius: 6px;

  &:hover {
    background: var(--ap-bg-muted);
  }

  &:focus-visible {
    outline: 2px solid var(--el-color-primary);
    outline-offset: -2px;
  }

  &__name {
    max-width: 160px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}
</style>
