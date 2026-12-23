<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { PermissionDiffOut } from '@/api/store';
import StatusTag from '@/components/common/StatusTag.vue';
import { changeRows } from './permissionChanges';

/**
 * 换版本前要确认的权限变化（store-v1.md 7.3、12.2）：升级、切换的对话框共用。
 * 扩大了权限的项标红、排在前面；没有变化时只有一句话。
 */
defineOptions({ name: 'PermissionChanges' });

const props = defineProps<{
  diff: PermissionDiffOut | null;
}>();

const { t } = useI18n();
const rows = computed(() => changeRows(props.diff, (key, named) => t(key, named ?? {})));
</script>

<template>
  <p v-if="rows.length === 0" class="permission-changes__same">
    {{ t('toolPackage.changes.same') }}
  </p>
  <ul v-else class="permission-changes">
    <li
      v-for="row in rows"
      :key="row.key"
      class="permission-changes__row"
      :class="{ 'is-expanded': row.expanded }"
    >
      <span class="permission-changes__kind">{{ t(`toolPackage.changes.kinds.${row.kind}`) }}</span>
      <span class="permission-changes__text">
        <code v-if="row.name" class="permission-changes__name">{{ row.name }}</code>
        <template v-if="row.change === 'changed'">
          <span>{{ row.before }}</span>
          <span aria-hidden="true">→</span>
          <span>{{ row.after }}</span>
        </template>
        <template v-else>
          <span>{{ t(`toolPackage.changes.${row.change}`) }}</span>
          <span v-if="row.after || row.before" class="permission-changes__detail">
            {{ row.after || row.before }}
          </span>
        </template>
      </span>
      <StatusTag v-if="row.expanded" tone="danger" :label="t('toolPackage.changes.expanded')" />
    </li>
  </ul>
</template>

<style scoped lang="scss">
.permission-changes {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0;
  margin: 0;
  font-size: 14px;
  line-height: 22px;
  list-style: none;

  &__row {
    display: grid;
    grid-template-columns: 88px minmax(0, 1fr) auto;
    gap: 12px;
    align-items: start;
    color: var(--ap-text-primary);
  }

  &__kind {
    color: var(--ap-text-secondary);
  }

  &__text {
    display: flex;
    flex-wrap: wrap;
    gap: 0 8px;
    align-items: baseline;
    min-width: 0;
  }

  &__name {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 13px;
    overflow-wrap: anywhere;
  }

  &__detail {
    color: var(--ap-text-secondary);
  }

  &__same {
    margin: 0;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }

  .is-expanded .permission-changes__text,
  .is-expanded .permission-changes__detail {
    color: var(--el-color-danger);
  }
}
</style>
