<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import { formatSize } from '@/views/knowledge/documents/documentFormat';
import ArgumentLines from '../ArgumentLines.vue';
import DetailBlock from '../DetailBlock.vue';
import type { ScriptRequest } from './scriptRequest';

/**
 * 确认卡片上脚本要拿到的参数和要写入的文件（store-v1.md 10.4）：都原样显示、不截断。
 * 文件列出路径和大小，内容点开看全文；都是模型写的，只按纯文本显示。
 */
defineProps<{ request: ScriptRequest }>();

const { t } = useI18n();
</script>

<template>
  <dl v-if="request.args.length > 0 || request.files.length > 0" class="script-request">
    <DetailBlock v-if="request.args.length > 0" :label="t('agentRuns.scripts.args')">
      <ArgumentLines :items="request.args" />
    </DetailBlock>
    <DetailBlock v-if="request.files.length > 0" :label="t('agentRuns.scripts.filesToWrite')">
      <dl class="script-request__files">
        <DetailBlock
          v-for="file in request.files"
          :key="file.path"
          class="script-request__file"
          :label="file.path"
          :text="file.text"
          foldable
        >
          <template #extra>{{ formatSize(file.size) }}</template>
        </DetailBlock>
      </dl>
    </DetailBlock>
  </dl>
  <div v-else class="script-request__none">{{ t('agentRuns.scripts.noArguments') }}</div>
</template>

<style scoped lang="scss">
.script-request {
  display: grid;
  gap: 8px;
  margin: 0;

  &__files {
    display: grid;
    gap: 4px;
    margin: 0;
  }

  &__file :deep(.detail-block__toggle) {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    color: var(--ap-text-primary);
  }

  &__none {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
