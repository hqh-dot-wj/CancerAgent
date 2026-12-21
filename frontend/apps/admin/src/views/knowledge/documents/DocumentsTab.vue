<script setup lang="ts">
import { computed, ref } from 'vue';
import { kbAllows, type KnowledgeTabProps, useTabActive } from '../tabs';
import DocumentDrawer from './DocumentDrawer.vue';
import DocumentTable from './DocumentTable.vue';
import DocumentToolbar from './DocumentToolbar.vue';
import FileDropZone from './FileDropZone.vue';
import UploadQueue from './UploadQueue.vue';
import { useDocumentList } from './useDocumentList';
import { useUploadQueue } from './useUploadQueue';

/**
 * 知识库详情页的「文档」页签（docs/design/admin-knowledge-v1.md 第 4.3 节）：
 * 筛选 + 上传（要 edit，可多选或拖进表格）→ 上传队列 → 文档表，点行打开详情抽屉。
 * 本页有会自己变化的行且页签显示时轮询；有文档走到终态、或上传、启停、删除成功时 emit('changed')，
 * 让详情页刷新文档数、分块数。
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

function openDocument(documentId: string): void {
  currentId.value = documentId;
  drawerOpen.value = true;
}
</script>

<template>
  <div class="documents-tab">
    <DocumentToolbar v-model="filters" :uploadable="editable" @pick="queue.add" />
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
    <DocumentDrawer v-if="currentId" v-model="drawerOpen" :kb-id="kb.id" :document-id="currentId" />
  </div>
</template>
