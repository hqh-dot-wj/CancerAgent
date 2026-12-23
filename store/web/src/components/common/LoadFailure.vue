<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { isNotFound, problemMessage } from '@/api/problem';
import EmptyState from './EmptyState.vue';

/** 一块数据没加载出来时的样子：不存在（404）只说一句，其他的写原因，带「重试」 */
const props = defineProps<{
  error: unknown;
  /** 404 时的说明，如「包不存在」；不给就用错误自己的说明 */
  missingText?: string;
}>();

const emit = defineEmits<{
  retry: [];
}>();

const { t } = useI18n();
const missing = computed(() => isNotFound(props.error));
const text = computed(() =>
  missing.value && props.missingText ? props.missingText : problemMessage(props.error),
);
</script>

<template>
  <EmptyState :text="text">
    <template v-if="!missing" #default>
      <ElButton link type="primary" @click="emit('retry')">{{ t('common.retry') }}</ElButton>
    </template>
  </EmptyState>
</template>
