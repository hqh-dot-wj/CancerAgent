<script setup lang="ts">
import { ElButton } from 'element-plus';
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';
import CenteredLayout from '@/layouts/CenteredLayout.vue';

/** 应用没启动起来（首屏的分块没了、断网），main.ts 用它顶替整个应用，不留白屏 */
defineOptions({ name: 'StartupFailureView' });

const { t } = useI18n();

function retry(): void {
  window.location.reload();
}
</script>

<template>
  <CenteredLayout>
    <EmptyState :text="t('errorPage.loadFailed')">
      <ElButton type="primary" @click="retry">{{ t('common.retry') }}</ElButton>
    </EmptyState>
  </CenteredLayout>
</template>
