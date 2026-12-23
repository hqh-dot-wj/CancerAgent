<script setup lang="ts">
import { Document } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import PlainText from '@/components/common/PlainText.vue';
import { formatSize } from '@/views/knowledge/documents/documentFormat';
import type { RunFile } from './runFiles';
import { useRunFileDownload } from './useRunFileDownload';

/** 产出的文件（store-v1.md 12.4）：名字、大小，点名字下载 */
const props = defineProps<{
  /** 正在看的那次运行：它的子运行产出的文件也从这里下 */
  runId: string;
  files: readonly RunFile[];
}>();

const { downloading, download } = useRunFileDownload(() => props.runId);
</script>

<template>
  <ul class="run-file-list">
    <li v-for="(file, index) in files" :key="index" class="run-file-list__item">
      <ElButton
        class="run-file-list__name"
        link
        type="primary"
        :icon="Document"
        :loading="downloading.has(file.id)"
        @click="download(file)"
      >
        <PlainText :text="file.name" />
      </ElButton>
      <span class="run-file-list__size">{{ formatSize(file.size) }}</span>
    </li>
  </ul>
</template>

<style scoped lang="scss">
.run-file-list {
  display: grid;
  gap: 4px;
  padding: 0;
  margin: 0;
  list-style: none;

  &__item {
    display: flex;
    gap: 8px;
    align-items: baseline;
    min-width: 0;
  }

  // 文件名可能很长：能换行，不把大小挤出去
  &__name {
    min-width: 0;
    height: auto;
    font-size: 13px;
    line-height: 20px;
    text-align: left;
    overflow-wrap: anywhere;
    white-space: normal;
  }

  &__size {
    flex: none;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
