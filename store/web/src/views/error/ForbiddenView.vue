<script setup lang="ts">
import { ElButton } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import EmptyState from '@/components/common/EmptyState.vue';
import CenteredLayout from '@/layouts/CenteredLayout.vue';

defineOptions({ name: 'ForbiddenView' });

const { t } = useI18n();
const router = useRouter();
</script>

<template>
  <CenteredLayout>
    <EmptyState :text="t('errorPage.forbidden')">
      <ElButton type="primary" @click="router.replace('/')">{{ t('common.backHome') }}</ElButton>
    </EmptyState>
  </CenteredLayout>
</template>
