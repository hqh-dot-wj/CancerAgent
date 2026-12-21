<script setup lang="ts">
import { computed, ref } from 'vue';
import { kbAllows, type KnowledgeTabProps, useTabActive } from '../tabs';
import DocumentDrawer from './DocumentDrawer.vue';
import DocumentTable from './DocumentTable.vue';
import DocumentToolbar from './DocumentToolbar.vue';
import FaqImportDialog from './FaqImportDialog.vue';
import FileDropZone from './FileDropZone.vue';
import UploadQueue from './UploadQueue.vue';
import { useDocumentList } from './useDocumentList';
import { useUploadQueue } from './useUploadQueue';
import WebImportDialog from './WebImportDialog.vue';

/**
 * 知识库详情页的「文档」页签：
 * 筛选 + 上传 / 导入问答 / 导入网页（要 edit）→ 上传队列 → 文档表，点行打开详情抽屉。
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

function onChanged(): void {
  void list.reload();
  emit('changed');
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
    <DocumentToolbar
      v-model="filters"
      :uploadable="editable"
      :allow-external="kb.allow_external_parse"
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
        :kb-id="kb.id"
        :list="list"
        :editable="editable"
        :describes-figures="describesFigures"
        @open="openDocument"
        @changed="onChanged"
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
