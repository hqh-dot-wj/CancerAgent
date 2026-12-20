<script setup lang="ts">
import { ElTag } from 'element-plus';
import type { RoleBrief } from '@/api/roles';

/** 直接绑定的角色；超级管理员（唯一的系统角色）用深色红标签，一眼区分 */
defineProps<{
  roles: RoleBrief[];
}>();
</script>

<template>
  <span class="role-tags">
    <ElTag
      v-for="role in roles"
      :key="role.id"
      size="small"
      disable-transitions
      :type="role.is_system ? 'danger' : 'info'"
      :effect="role.is_system ? 'dark' : 'light'"
    >
      {{ role.name }}
    </ElTag>
  </span>
</template>

<style scoped lang="scss">
.role-tags {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: center;
}
</style>
