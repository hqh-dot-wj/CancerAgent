<script setup lang="ts">
import { ElTableColumn } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { listParagraphs, type ParagraphOut } from '@/api/knowledgeDocuments';
import CursorTable from '@/components/common/CursorTable.vue';
import { useCursorList } from '@/composables/useCursorList';
import ParagraphItem from './ParagraphItem.vue';

/** 文档正在提供检索的版本的段落，按文档内顺序，游标分页（分页条显示「共 N 条」） */
const props = defineProps<{
  kbId: string;
  documentId: string;
}>();

const { t } = useI18n();
const list = useCursorList<ParagraphOut>((cursor) =>
  listParagraphs(props.kbId, props.documentId, cursor),
);
</script>

<template>
  <CursorTable
    class="paragraph-list"
    :list="list"
    :empty-text="t('kbDocuments.detail.paragraphsEmpty')"
    :show-header="false"
    row-key="id"
  >
    <!-- @vue-generic {ParagraphOut} -->
    <ElTableColumn :label="t('kbDocuments.detail.paragraphs')">
      <template #default="{ row }">
        <ParagraphItem :paragraph="row" />
      </template>
    </ElTableColumn>
  </CursorTable>
</template>
