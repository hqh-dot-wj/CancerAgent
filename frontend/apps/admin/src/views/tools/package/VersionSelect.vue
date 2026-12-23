<script setup lang="ts">
import { ElOption, ElSelect } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { StoreVersionItem } from '@/api/store';
import StatusTag from '@/components/common/StatusTag.vue';

/** 选要安装、要升级到的版本（store-v1.md 12.1、12.2）：版本号高的在前，预发布的标出来 */
defineOptions({ name: 'PackageVersionSelect' });

defineProps<{
  versions: readonly StoreVersionItem[];
}>();

const selected = defineModel<string>({ required: true });

const { t } = useI18n();
</script>

<template>
  <ElSelect v-model="selected" class="version-select" :aria-label="t('toolStore.dialog.version')">
    <ElOption
      v-for="item in versions"
      :key="item.version"
      :value="item.version"
      :label="item.version"
    >
      <span class="version-select__option">
        {{ item.version }}
        <StatusTag v-if="item.prerelease" :label="t('toolPackage.prerelease')" />
      </span>
    </ElOption>
  </ElSelect>
</template>

<style scoped lang="scss">
.version-select {
  &__option {
    display: inline-flex;
    gap: 8px;
    align-items: center;
  }
}
</style>
