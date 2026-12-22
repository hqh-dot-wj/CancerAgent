<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue';
import type { DocumentBatchOut, DocumentOut } from '@/api/knowledgeDocuments';
import { kbAllows, type KnowledgeTabProps, useDocumentsJump, useTabActive } from '../tabs';
import DocumentBatchBar from './DocumentBatchBar.vue';
import DocumentDrawer from './DocumentDrawer.vue';
import DocumentTable from './DocumentTable.vue';
import DocumentToolbar from './DocumentToolbar.vue';
import FaqImportDialog from './FaqImportDialog.vue';
import FileDropZone from './FileDropZone.vue';
import UploadQueue from './UploadQueue.vue';
import { useDocumentList } from './useDocumentList';
import { useDocumentTags } from './useDocumentTags';
import { useUploadQueue } from './useUploadQueue';
import WebImportDialog from './WebImportDialog.vue';

/**
 * 知识库详情页的「文档」页签：
 * 筛选 + 上传 / 导入问答 / 导入网页（要 edit）→ 上传队列 → 文档表，点行打开详情抽屉。
 * 勾选文档后工具栏换成批量操作（要 edit）。页头点「失败 n」「处理中 n」跳过来时带上状态筛选。
 */
defineOptions({ name: 'KnowledgeDocumentsTab' });

const props = defineProps<KnowledgeTabProps>();

const emit = defineEmits<{
  changed: [];
}>();

const editable = computed(() => kbAllows(props.kb, 'edit'));
const describesFigures = computed(() => props.kb.figure_mode === 'describe');
const { filters, list } = useDocumentList({
  kbId: () => props.kb.id,
  active: useTabActive('documents'),
  onSettled: () => emit('changed'),
});
const documentTags = useDocumentTags(() => props.kb.id);
const table = ref<InstanceType<typeof DocumentTable>>();
const selection = shallowRef<DocumentOut[]>([]);

const jump = useDocumentsJump();
watch(
  () => jump?.pendingStatus.value,
  (status) => {
    if (jump && status) {
      filters.value = { ...filters.value, status };
      jump.pendingStatus.value = null;
    }
  },
  { immediate: true },
);

function onChanged(): void {
  void list.reload();
  void documentTags.reload();
  emit('changed');
}

function onBatchDone(result: DocumentBatchOut): void {
  table.value?.keepSelected(new Set(result.failed.map((item) => item.document_id)));
  onChanged();
}

const queue = useUploadQueue({ kbId: () => props.kb.id, onSubmitted: onChanged });

const drawerOpen = ref(false);
const currentId = ref<string>();
const faqOpen = ref(false);
const webOpen = ref(false);

function openDocument(documentId: string): void {
  currentId.value = documentId;
  drawerOpen.value = true;
}
</script>

<template>
  <div class="documents-tab">
    <DocumentBatchBar
      v-if="editable && selection.length > 0"
      :kb-id="kb.id"
      :selection="selection"
      @done="onBatchDone"
      @clear="table?.keepSelected(new Set())"
    />
    <DocumentToolbar
      v-else
      v-model="filters"
      :uploadable="editable"
      :allow-external="kb.allow_external_parse"
      :tag-options="documentTags.tags.value"
      @pick="queue.add"
      @import-faq="faqOpen = true"
      @import-web="webOpen = true"
    />
    <UploadQueue
      v-if="queue.tasks.length > 0"
      :tasks="queue.tasks"
      @retry="queue.retry"
      @remove="queue.remove"
      @view="openDocument"
    />
    <FileDropZone :disabled="!editable" @files="queue.add">
      <DocumentTable
        ref="table"
        :kb-id="kb.id"
        :list="list"
        :editable="editable"
        :describes-figures="describesFigures"
        @open="openDocument"
        @changed="onChanged"
        @selection-change="selection = $event"
      />
    </FileDropZone>
    <DocumentDrawer
      v-if="currentId"
      v-model="drawerOpen"
      :kb-id="kb.id"
      :document-id="currentId"
      :editable="editable"
      @changed="onChanged"
    />
    <FaqImportDialog v-if="editable" v-model="faqOpen" :kb-id="kb.id" @imported="onChanged" />
    <WebImportDialog v-if="editable" v-model="webOpen" :kb-id="kb.id" @imported="onChanged" />
  </div>
</template>
