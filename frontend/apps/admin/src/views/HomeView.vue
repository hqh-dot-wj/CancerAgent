<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';

/** 首页：路由会先跳到第一个有权限的菜单页，只有一个都没有时才停在这里 */
defineOptions({
  name: 'AdminHomeView',
});

const { t } = useI18n();
</script>

<template>
  <EmptyState :text="t('common.noFeature')" />
</template>
