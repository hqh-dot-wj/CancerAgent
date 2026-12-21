<script setup lang="ts">
import { Close } from '@element-plus/icons-vue';
import { ElButton, ElProgress } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { canRetry, duplicateOf, failureMessage } from './uploadFailure';
import type { UploadTask } from './useUploadQueue';

/**
 * 上传队列：每个文件一行，文件名、进度条、状态。失败时显示原因；值得重试的附「重试」，
 * 重复的附「查看」（打开已有文档）；结束的行可以移走。
 */
defineProps<{
  tasks: readonly UploadTask[];
}>();

const emit = defineEmits<{
  retry: [task: UploadTask];
  remove: [task: UploadTask];
  view: [documentId: string];
}>();

const PERCENT = 100;
/** 计算指纹时进度条用动画表示「在算」，宽度取个中间值 */
const INDETERMINATE_PERCENT = 40;

const { t } = useI18n();

function percent(task: UploadTask): number {
  return task.phase === 'hashing' ? INDETERMINATE_PERCENT : Math.round(task.progress * PERCENT);
}

function barStatus(task: UploadTask): 'success' | 'exception' | undefined {
  if (task.phase === 'submitted') {
    return 'success';
  }
  return task.phase === 'failed' ? 'exception' : undefined;
}

function statusText(task: UploadTask): string {
  switch (task.phase) {
    case 'waiting':
      return t('kbDocuments.queue.waiting');
    case 'hashing':
      return t('kbDocuments.queue.hashing');
    case 'uploading':
      return t('kbDocuments.queue.uploading', { percent: Math.round(task.progress * PERCENT) });
    case 'submitted':
      return t('kbDocuments.queue.submitted');
    default:
      return task.failure ? failureMessage(task.failure) : '';
  }
}

function retryable(task: UploadTask): boolean {
  return task.phase === 'failed' && (!task.failure || canRetry(task.failure));
}
</script>

<template>
  <ul class="upload-queue">
    <li v-for="task in tasks" :key="task.key" class="upload-queue__item">
      <span class="upload-queue__name" :title="task.file.name">{{ task.file.name }}</span>
      <ElProgress
        class="upload-queue__bar"
        :percentage="percent(task)"
        :status="barStatus(task)"
        :indeterminate="task.phase === 'hashing'"
        :show-text="false"
      />
      <span class="upload-queue__status" :class="`is-${task.phase}`">{{ statusText(task) }}</span>
      <span class="upload-queue__actions">
        <ElButton
          v-if="duplicateOf(task.failure)"
          link
          type="primary"
          @click="emit('view', duplicateOf(task.failure) ?? '')"
        >
          {{ t('kbDocuments.actions.view') }}
        </ElButton>
        <ElButton v-if="retryable(task)" link type="primary" @click="emit('retry', task)">
          {{ t('kbDocuments.actions.retry') }}
        </ElButton>
        <ElButton
          v-if="task.phase === 'failed'"
          link
          :icon="Close"
          :aria-label="t('kbDocuments.actions.remove')"
          @click="emit('remove', task)"
        />
      </span>
    </li>
  </ul>
</template>

<style scoped lang="scss">
.upload-queue {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 16px;
  margin: 0 0 12px;
  list-style: none;
  background: var(--el-fill-color-light);
  border-radius: 4px;

  &__item {
    display: grid;
    grid-template-columns: minmax(0, 2fr) minmax(120px, 3fr) minmax(0, 2fr) auto;
    gap: 12px;
    align-items: center;
    font-size: 13px;
  }

  &__name {
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--el-text-color-primary);
    white-space: nowrap;
  }

  &__status {
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--el-text-color-secondary);
    white-space: nowrap;

    &.is-submitted {
      color: var(--el-color-success);
    }

    &.is-failed {
      color: var(--el-color-danger);
      white-space: normal;
    }
  }

  &__actions {
    display: inline-flex;
    gap: 8px;
    align-items: center;
    justify-content: flex-end;
    min-width: 0;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
