<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import { AuditList } from '@/components/audit';
import PageHeader from '@/components/common/PageHeader.vue';

defineOptions({ name: 'AuditView' });

const { t } = useI18n();
</script>

<template>
  <PageHeader :title="t('menus.audit')" />
  <AuditList />
</template>
