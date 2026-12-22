<script setup lang="ts">
import { ElButton, vLoading } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { listChunks } from '@/api/knowledgeDocuments';
import { problemMessage } from '@/api/problem';
import StatusTag from '@/components/common/StatusTag.vue';
import { useCursorList } from '@/composables/useCursorList';

/**
 * 一个段落在线版本的分块，展开时才挂载、请求：类别（正文、关联问题）+ 正文；停用的分块变淡。
 * 一段的分块不多，超过一页时末尾有上一页、下一页。
 */
defineOptions({ name: 'ChunkList' });

const props = defineProps<{
  kbId: string;
  documentId: string;
  paragraphId: string;
}>();

/** ChunkOut.source_type：0 正文，1 关联问题 */
const QUESTION_SOURCE = 1;

const { t } = useI18n();
const list = useCursorList((cursor) =>
  listChunks(props.kbId, props.documentId, { paragraph_id: props.paragraphId, cursor }),
);
</script>

<template>
  <div v-loading="list.loading" class="chunk-list">
    <p v-if="list.error" class="chunk-list__empty">
      {{ problemMessage(list.error) }}
      <ElButton link type="primary" size="small" @click="list.reload()">
        {{ t('common.retry') }}
      </ElButton>
    </p>
    <p v-else-if="!list.loading && list.items.length === 0" class="chunk-list__empty">
      {{ t('kbDocuments.detail.chunksEmpty') }}
    </p>
    <ol v-else class="chunk-list__items">
      <li
        v-for="chunk in list.items"
        :key="chunk.id"
        class="chunk-list__item"
        :class="{ 'is-disabled': !chunk.enabled }"
      >
        <StatusTag
          :tone="chunk.source_type === QUESTION_SOURCE ? 'primary' : 'info'"
          :label="
            chunk.source_type === QUESTION_SOURCE
              ? t('kbDocuments.detail.chunkQuestion')
              : t('kbDocuments.detail.chunkBody')
          "
        />
        <span class="chunk-list__content">{{ chunk.content }}</span>
      </li>
    </ol>
    <div v-if="list.hasPrev || list.hasNext" class="chunk-list__nav">
      <ElButton link type="primary" size="small" :disabled="!list.hasPrev" @click="list.prev()">
        {{ t('common.prevPage') }}
      </ElButton>
      <ElButton link type="primary" size="small" :disabled="!list.hasNext" @click="list.next()">
        {{ t('common.nextPage') }}
      </ElButton>
    </div>
  </div>
</template>

<style scoped lang="scss">
.chunk-list {
  width: 100%;
  min-height: 32px;
  padding: 8px 12px;
  background: var(--el-fill-color-lighter);
  border-radius: 4px;

  &__empty {
    margin: 0;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__items {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 0;
    margin: 0;
    list-style: none;
  }

  &__item {
    display: flex;
    gap: 8px;
    align-items: flex-start;

    &.is-disabled {
      opacity: 0.6;
    }
  }

  &__nav {
    display: flex;
    gap: 8px;
    margin-top: 6px;
  }

  &__content {
    font-size: 12px;
    line-height: 20px;
    color: var(--el-text-color-regular);
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }
}
</style>
