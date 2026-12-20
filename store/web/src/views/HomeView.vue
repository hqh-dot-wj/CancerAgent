<script setup lang="ts">
import { useI18n } from 'vue-i18n';

defineOptions({
  name: 'StoreHomeView',
});

const { t } = useI18n();
</script>

<template>
  <main class="store-placeholder">
    <h1 class="store-placeholder__title">{{ t('store.title') }}</h1>
    <p class="store-placeholder__desc">{{ t('store.ready') }}</p>
  </main>
</template>

<style scoped lang="scss">
.store-placeholder {
  padding: 24px;

  &__title {
    margin: 0 0 8px;
    font-size: 20px;
    font-weight: 600;
  }

  &__desc {
    margin: 0;
    color: #475569;
  }
}
</style>
