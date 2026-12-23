<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';

/** 首页由守卫直接跳到第一个能用的页面；一个都没有时（被移出了发布者）才停在这里 */
defineOptions({ name: 'HomeView' });

const { t } = useI18n();
</script>

<template>
  <EmptyState :text="t('common.noFeature')" />
</template>
