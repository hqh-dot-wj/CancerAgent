<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElDescriptions, ElDescriptionsItem } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { UserOut } from '@/api/users';

/** 资料页签：只读；姓名在抽屉标题，编辑走头部的「编辑资料」 */
defineProps<{
  user: UserOut;
}>();

const { t } = useI18n();
</script>

<template>
  <ElDescriptions :column="1" border label-width="120px">
    <ElDescriptionsItem :label="t('users.fields.username')">{{ user.username }}</ElDescriptionsItem>
    <ElDescriptionsItem :label="t('users.fields.email')">
      {{ user.email || EMPTY_VALUE }}
    </ElDescriptionsItem>
    <ElDescriptionsItem :label="t('users.fields.createdAt')">
      {{ formatDateTime(user.created_at) }}
    </ElDescriptionsItem>
    <ElDescriptionsItem :label="t('users.fields.lastLogin')">
      {{ formatDateTime(user.last_login_at) }}
    </ElDescriptionsItem>
  </ElDescriptions>
</template>
