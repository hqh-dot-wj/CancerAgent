<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { PackageToolOut } from '@/api/packages';
import StatusTag from '@/components/common/StatusTag.vue';

/**
 * 从仓库装的工具在页头的读数（store-v1.md 12.2）：当前版本；仓库里有更高的正式版时标出是哪一个，
 * 当前版本被发布者撤回时标「已撤回」（照常能用）。风险等级在「概览」的权限摘要里，这里不重复。
 */
defineOptions({ name: 'PackageReadings' });

defineProps<{
  pkg: PackageToolOut;
}>();

const { t } = useI18n();
</script>

<template>
  <span class="package-readings">
    <span class="package-readings__label">{{ t('toolPackage.overview.version') }}</span>
    <span class="package-readings__value">{{ pkg.version }}</span>
    <StatusTag v-if="pkg.withdrawn" :label="t('toolPackage.withdrawn')" />
    <StatusTag
      v-if="pkg.latest_version"
      tone="warning"
      :label="`${t('toolPackage.updateAvailable')} ${pkg.latest_version}`"
    />
  </span>
</template>

<style scoped lang="scss">
.package-readings {
  display: inline-flex;
  gap: 6px;
  align-items: center;

  &__label {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__value {
    font-size: 14px;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-primary);
  }
}
</style>
