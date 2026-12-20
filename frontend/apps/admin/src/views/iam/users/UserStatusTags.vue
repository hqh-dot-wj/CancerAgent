<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { UserOut } from '@/api/users';
import StatusTag from '@/components/common/StatusTag.vue';
import { userStatusTag } from './userRules';

/** 账号状态：正常 / 已停用 / 已锁定 三选一，待改密另加一个短标签 */
const props = defineProps<{
  user: Pick<UserOut, 'status' | 'locked' | 'must_change_password'>;
}>();

const { t } = useI18n();
const tag = computed(() => userStatusTag(props.user));
</script>

<template>
  <span class="user-status">
    <StatusTag :tone="tag.tone" :label="t(`users.status.${tag.key}`)" />
    <StatusTag
      v-if="user.must_change_password"
      tone="primary"
      :label="t('users.status.mustChangePassword')"
    />
  </span>
</template>

<style scoped lang="scss">
.user-status {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: center;
}
</style>
