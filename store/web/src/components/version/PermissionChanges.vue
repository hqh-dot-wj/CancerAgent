<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { PermissionChange } from '@/api/types';
import StatusTag from '@/components/common/StatusTag.vue';
import { revealInvisible } from '@/utils/invisible';
import { changeText } from './permissions';

/** 和上一个已发布版本相比的权限变化，扩大的标红（docs/design/store-v1.md 3.6） */
defineProps<{
  changes: readonly PermissionChange[];
}>();

const { t } = useI18n();
</script>

<template>
  <ul class="permission-changes">
    <li
      v-for="(change, index) in changes"
      :key="index"
      class="permission-changes__item"
      :class="{ 'is-expanded': change.expanded }"
    >
      <span class="permission-changes__change">{{ t(`permissions.change.${change.change}`) }}</span>
      <span class="permission-changes__kind">{{ t(`permissions.kind.${change.kind}`) }}</span>
      <span class="permission-changes__detail">
        <span v-if="change.name !== null" class="mono">{{ revealInvisible(change.name) }}</span>
        <span v-if="changeText(change, t).before">{{ changeText(change, t).before }}</span>
        <span v-if="change.change === 'changed'" aria-hidden="true">→</span>
        <span v-if="changeText(change, t).after">{{ changeText(change, t).after }}</span>
      </span>
      <StatusTag v-if="change.expanded" tone="danger" :label="t('permissions.expanded')" />
    </li>
  </ul>
</template>

<style scoped lang="scss">
.permission-changes {
  padding: 0;
  margin: 0;
  overflow: hidden;
  list-style: none;
  background: var(--ap-bg-surface);
  border: 1px solid var(--ap-border-color);
  border-radius: 6px;

  &__item {
    display: flex;
    gap: 12px;
    align-items: center;
    min-height: 40px;
    padding: 6px 16px;

    + .permission-changes__item {
      border-top: 1px solid var(--ap-border-color);
    }

    &.is-expanded {
      color: var(--el-color-danger);
      background: var(--el-color-danger-light-9);
    }
  }

  &__change {
    flex: none;
    width: 40px;
  }

  &__kind {
    flex: none;
    width: 96px;
  }

  &__detail {
    display: flex;
    flex: 1;
    flex-wrap: wrap;
    gap: 4px 8px;
    min-width: 0;
  }
}
</style>
