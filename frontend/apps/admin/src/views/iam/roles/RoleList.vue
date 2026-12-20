<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { RoleOut } from '@/api/roles';
import StatusTag from '@/components/common/StatusTag.vue';
import { roleUsage } from './roleRules';

defineOptions({ name: 'RoleList' });

/** 左侧角色列表：名称、系统角色的「系统」标签，以及淡色的分配情况（如「3 人 · 1 个部门」） */
const props = defineProps<{
  roles: RoleOut[];
}>();

/** 选中的角色 id */
const selected = defineModel<string>({ required: true });

const USAGE_SEPARATOR = ' · ';

const { t } = useI18n();

const items = computed(() =>
  props.roles.map((role) => ({
    role,
    usage: roleUsage(role)
      .map((part) => t(part.key, part.count))
      .join(USAGE_SEPARATOR),
  })),
);
</script>

<template>
  <ul class="role-list">
    <li v-for="{ role, usage } in items" :key="role.id">
      <button
        type="button"
        class="role-list__item"
        :class="{ 'is-active': role.id === selected }"
        :aria-current="role.id === selected ? 'true' : undefined"
        @click="selected = role.id"
      >
        <span class="role-list__head">
          <span class="role-list__name">{{ role.name }}</span>
          <StatusTag v-if="role.is_system" :label="t('roles.system')" />
        </span>
        <span v-if="usage" class="role-list__usage">{{ usage }}</span>
      </button>
    </li>
  </ul>
</template>

<style scoped lang="scss">
.role-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 0;
  margin: 0;
  list-style: none;

  &__item {
    display: flex;
    flex-direction: column;
    gap: 2px;
    width: 100%;
    padding: 8px 12px;
    font: inherit;
    color: var(--ap-text-primary);
    text-align: left;
    cursor: pointer;
    background: transparent;
    border: 0;
    border-radius: 6px;

    &:hover {
      background: var(--el-fill-color-light);
    }

    &:focus-visible {
      outline: 2px solid var(--el-color-primary);
      outline-offset: -2px;
    }

    &.is-active {
      color: var(--el-color-primary);
      background: var(--el-color-primary-light-9);
    }
  }

  &__head {
    display: flex;
    gap: 6px;
    align-items: center;
    min-width: 0;
  }

  &__name {
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 14px;
    line-height: 22px;
    white-space: nowrap;
  }

  &__usage {
    font-size: 12px;
    line-height: 18px;
    color: var(--el-text-color-secondary);
  }
}
</style>
