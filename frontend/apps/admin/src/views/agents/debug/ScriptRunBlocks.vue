<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import type { StatusTone } from '@/components/common/types';
import { formatSize } from '@/views/knowledge/documents/documentFormat';
import ArgumentLines from './ArgumentLines.vue';
import DetailBlock from './DetailBlock.vue';
import type { ChangeKind, SkillCallView } from './skillCalls';
import StreamBlocks from './StreamBlocks.vue';

/**
 * 技能的脚本跑了什么、结果怎样（store-v1.md 10.4、12.4），放在 dl 里：命令行参数、写入的文件名、
 * 标准输出、标准错误、工作区的变化。空的不列；退出码在标题行。
 */
defineProps<{ run: SkillCallView }>();

const CHANGE_TONE: Readonly<Record<ChangeKind, StatusTone>> = {
  added: 'success',
  modified: 'primary',
  deleted: 'danger',
};

const { t } = useI18n();
</script>

<template>
  <DetailBlock
    v-if="run.args?.length"
    :label="t('agentRuns.scripts.args')"
    :truncated="run.argsTruncated"
  >
    <ArgumentLines :items="run.args" />
  </DetailBlock>
  <DetailBlock v-if="run.files?.length" :label="t('agentRuns.scripts.files')">
    <ArgumentLines :items="run.files" />
  </DetailBlock>
  <StreamBlocks :streams="run" />
  <DetailBlock
    v-if="run.changes.length > 0"
    :label="t('agentRuns.scripts.changes')"
    :truncated="run.changesTruncated"
  >
    <ul class="script-changes">
      <li v-for="change in run.changes" :key="change.path" class="script-changes__item">
        <StatusTag
          :tone="CHANGE_TONE[change.kind]"
          :label="t(`agentRuns.scripts.change.${change.kind}`)"
        />
        <code class="script-changes__path">{{ change.path }}</code>
        <span v-if="change.kind !== 'deleted'" class="script-changes__size">
          {{ formatSize(change.size) }}
        </span>
      </li>
    </ul>
  </DetailBlock>
</template>

<style scoped lang="scss">
.script-changes {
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

  &__path {
    min-width: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
  }

  &__size {
    flex: none;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
