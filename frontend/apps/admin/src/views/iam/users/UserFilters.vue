<script setup lang="ts">
import { Can } from '@agent-platform/auth';
import { ElInput, ElOption, ElSelect } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { GroupOut } from '@/api/groups';
import type { RoleOut } from '@/api/roles';
import type { UserStatus } from '@/api/users';
import FilterBar from '@/components/common/FilterBar.vue';
import GroupTreeSelect from '@/components/iam/GroupTreeSelect.vue';
import { useDebounced } from '@/composables/useDebounced';
import { SEARCH_MAX_LENGTH, USER_STATUSES, type UserFilterState } from './userForm';

/**
 * 用户列表的筛选行：关键词、状态、部门（含下级）、角色。每次变化给出新对象，
 * 父组件 watch 它重置列表。部门、角色筛选要能读部门、角色，没有权限时不出现。
 * 关键词停止输入一会儿才查询；回车、清空立即查询。
 */
defineProps<{
  groups: GroupOut[];
  roles: RoleOut[];
}>();

const model = defineModel<UserFilterState>({ required: true });

const { t } = useI18n();
const keyword = ref(model.value.q);
const search = useDebounced((value: string) => {
  const q = value.trim();
  if (q !== model.value.q) {
    update({ q });
  }
});

function update(patch: Partial<UserFilterState>): void {
  model.value = { ...model.value, ...patch };
}

const status = computed({
  get: () => model.value.status,
  set: (value: UserStatus | undefined) => update({ status: value || undefined }),
});

const groupIds = computed({
  get: () => model.value.groupIds,
  set: (value: string[]) => update({ groupIds: value }),
});

const roleId = computed({
  get: () => model.value.roleId,
  set: (value: string | undefined) => update({ roleId: value || undefined }),
});
</script>

<template>
  <FilterBar>
    <ElInput
      v-model="keyword"
      class="user-filters__keyword"
      :placeholder="t('users.search')"
      :aria-label="t('users.search')"
      :maxlength="SEARCH_MAX_LENGTH"
      clearable
      @input="search.schedule"
      @change="search.flush"
      @clear="search.flush('')"
    />
    <ElSelect
      v-model="status"
      :placeholder="t('users.fields.status')"
      :aria-label="t('users.fields.status')"
      clearable
    >
      <ElOption
        v-for="value in USER_STATUSES"
        :key="value"
        :value="value"
        :label="t(`users.status.${value}`)"
      />
    </ElSelect>
    <Can perm="iam.group.read">
      <GroupTreeSelect v-model="groupIds" :groups="groups" />
    </Can>
    <Can perm="iam.role.read">
      <ElSelect
        v-model="roleId"
        :placeholder="t('users.roleFilter')"
        :aria-label="t('users.roleFilter')"
        clearable
        filterable
      >
        <ElOption v-for="role in roles" :key="role.id" :value="role.id" :label="role.name" />
      </ElSelect>
    </Can>
  </FilterBar>
</template>

<style scoped lang="scss">
// 关键词是主要的筛选项，比其他控件宽一些，英文占位也放得下
.filter-bar .user-filters__keyword.el-input {
  width: 240px;
}
</style>
