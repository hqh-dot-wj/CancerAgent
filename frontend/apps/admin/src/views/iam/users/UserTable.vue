<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElButton, ElTableColumn } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { UserOut } from '@/api/users';
import CursorTable from '@/components/common/CursorTable.vue';
import type { CursorList } from '@/composables/useCursorList';
import RoleTags from './RoleTags.vue';
import UserStatusTags from './UserStatusTags.vue';

/** 用户列表：点行或「详情」打开详情抽屉 */
defineProps<{
  list: CursorList<UserOut>;
}>();

const emit = defineEmits<{
  open: [user: UserOut];
}>();

const { t } = useI18n();

// ElTableColumn 收集列定义时会拿空行 {} 调一次插槽，那时没有 groups、roles
function groupNames(groups: UserOut['groups'] | undefined): string {
  return groups?.map((group) => group.name).join(t('users.separator')) || EMPTY_VALUE;
}
</script>

<template>
  <div class="user-table">
    <CursorTable
      :list="list"
      :empty-text="t('users.empty')"
      row-key="id"
      @row-click="(row: UserOut) => emit('open', row)"
    >
      <!-- @vue-generic {UserOut} -->
      <ElTableColumn :label="t('users.fields.user')" min-width="200">
        <template #default="{ row }">
          <span class="user-table__name">{{ row.display_name }}</span>
          <span class="user-table__username">{{ row.username }}</span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {UserOut} -->
      <ElTableColumn :label="t('users.fields.groups')" min-width="160">
        <template #default="{ row }">{{ groupNames(row.groups) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {UserOut} -->
      <ElTableColumn :label="t('users.fields.roles')" min-width="200">
        <template #default="{ row }">
          <RoleTags v-if="row.roles?.length" :roles="row.roles" />
          <template v-else>{{ EMPTY_VALUE }}</template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {UserOut} -->
      <ElTableColumn :label="t('users.fields.status')" min-width="150">
        <template #default="{ row }">
          <UserStatusTags :user="row" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {UserOut} -->
      <ElTableColumn :label="t('users.fields.lastLogin')" width="180">
        <template #default="{ row }">
          {{ formatDateTime(row.last_login_at) }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {UserOut} -->
      <ElTableColumn :label="t('users.fields.actions')" width="100" fixed="right">
        <template #default="{ row }">
          <ElButton link type="primary" @click.stop="emit('open', row)">
            {{ t('users.detail') }}
          </ElButton>
        </template>
      </ElTableColumn>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.user-table {
  :deep(.el-table__row) {
    cursor: pointer;
  }

  &__name {
    color: var(--ap-text-primary);
  }

  &__username {
    margin-left: 8px;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
