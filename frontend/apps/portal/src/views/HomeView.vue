<script setup lang="ts">
import { useI18n } from 'vue-i18n';

defineOptions({
  name: 'PortalHomeView',
});

const { t } = useI18n();
</script>

<template>
  <section class="portal-placeholder">
    <h1 class="portal-placeholder__title">{{ t('portal.title') }}</h1>
  </section>
</template>

<style scoped lang="scss">
.portal-placeholder {
  padding: 24px;

  &__title {
    margin: 0;
    font-size: 20px;
    font-weight: 600;
  }
}
</style>
