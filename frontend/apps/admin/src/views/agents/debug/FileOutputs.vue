<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import RunFileList from './RunFileList.vue';
import type { FileOutput } from './runFiles';

/** 步骤的输出里是文件的几项（store-v1.md 12.4）：输出名、文件；个数超过上限没有保存的写在最后 */
defineProps<{
  runId: string;
  outputs: readonly FileOutput[];
  /** 没有保存的文件数 */
  skipped: number;
}>();

const { t } = useI18n();
</script>

<template>
  <div class="file-outputs">
    <div v-for="output in outputs" :key="output.name" class="file-outputs__item">
      <code class="file-outputs__name">{{ output.name }}</code>
      <RunFileList :run-id="runId" :files="output.files" />
    </div>
    <span v-if="skipped > 0" class="file-outputs__skipped">
      {{ t('agentRuns.files.skipped', { n: skipped }) }}
    </span>
  </div>
</template>

<style scoped lang="scss">
.file-outputs {
  display: grid;
  gap: 6px;

  &__item {
    display: grid;
    gap: 2px;
    min-width: 0;
  }

  &__name {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__skipped {
    font-size: 12px;
    color: var(--el-color-warning);
  }
}
</style>
