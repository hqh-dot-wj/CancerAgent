<script setup lang="ts">
import { Can } from '@agent-platform/auth';
import { ElButton } from 'element-plus';
import { ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { listUsers, type UserOut } from '@/api/users';
import PageHeader from '@/components/common/PageHeader.vue';
import { useCursorList } from '@/composables/useCursorList';
import UserCreateDialog from './users/UserCreateDialog.vue';
import UserDrawer from './users/UserDrawer.vue';
import UserFilters from './users/UserFilters.vue';
import UserTable from './users/UserTable.vue';
import { emptyFilters, userListQuery } from './users/userForm';
import { useReferenceData } from './users/useReferenceData';

/**
 * 用户页（/iam/users，要 iam.user.read）：筛选 + 游标表格，点行打开详情抽屉；
 * 新建用户后展示一次初始密码。部门、角色列表整页共用一份。
 */
defineOptions({ name: 'IamUsersView' });

const { t } = useI18n();
const filters = ref(emptyFilters());
const list = useCursorList((cursor) => listUsers({ ...userListQuery(filters.value), cursor }));
const { groups, roles } = useReferenceData();

const creating = ref(false);
const drawerOpen = ref(false);
const current = shallowRef<UserOut>();

watch(filters, () => void list.reset());

function openUser(user: UserOut): void {
  current.value = user;
  drawerOpen.value = true;
}

function onChanged(user: UserOut): void {
  current.value = user;
  void list.reload();
}

function onDeleted(): void {
  drawerOpen.value = false;
  void list.reload();
}
</script>

<template>
  <div class="users-view">
    <PageHeader :title="t('menus.users')">
      <template #actions>
        <Can perm="iam.user.create">
          <ElButton type="primary" @click="creating = true">{{ t('users.create') }}</ElButton>
        </Can>
      </template>
    </PageHeader>
    <UserFilters v-model="filters" :groups="groups" :roles="roles" />
    <UserTable :list="list" @open="openUser" />
    <UserCreateDialog v-model="creating" :groups="groups" @created="list.reset()" />
    <UserDrawer
      v-if="current"
      v-model="drawerOpen"
      :user="current"
      :groups="groups"
      :roles="roles"
      @changed="onChanged"
      @deleted="onDeleted"
    />
  </div>
</template>
