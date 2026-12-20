<script setup lang="ts">
import { ArrowDown } from '@element-plus/icons-vue';
import { ElDropdown, ElDropdownItem, ElDropdownMenu, ElIcon } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { useSignOut } from '@/composables/useSignOut';
import { ROUTE_NAMES } from '@/router/routes';
import { useSessionStore } from '@/stores/session';

/** 顶部栏右侧：当前用户姓名，下拉里是修改密码、退出登录 */
const { t } = useI18n();
const router = useRouter();
const session = useSessionStore();
const signOut = useSignOut();

const displayName = computed(
  () => session.me?.user.display_name || session.me?.user.username || '',
);

async function onCommand(command: string | number | object): Promise<void> {
  if (command === 'password') {
    await router.push({ name: ROUTE_NAMES.password });
    return;
  }
  if (command === 'logout') {
    await signOut();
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
        <ElDropdownItem command="password">{{ t('auth.changePassword') }}</ElDropdownItem>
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
    background: var(--ap-bg-page);
  }

  // 键盘聚焦要看得见（与角色列表同一种焦点环）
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
