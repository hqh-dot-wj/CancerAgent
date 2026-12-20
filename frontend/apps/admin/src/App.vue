<script setup lang="ts">
import en from 'element-plus/es/locale/lang/en';
import zhCn from 'element-plus/es/locale/lang/zh-cn';
import { computed } from 'vue';
import { RouterView } from 'vue-router';
import { useAppStore } from '@/stores/app';

const appStore = useAppStore();
const elLocale = computed(() => (appStore.locale === 'en' ? en : zhCn));
</script>

<template>
  <ElConfigProvider :locale="elLocale">
    <RouterView />
  </ElConfigProvider>
</template>
