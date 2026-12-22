<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElMessage, ElTableColumn } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { listParagraphs, type ParagraphOut } from '@/api/knowledgeDocuments';
import { deleteParagraph, updateParagraph } from '@/api/knowledgeParagraphs';
import { showProblem } from '@/api/problem';
import CursorTable from '@/components/common/CursorTable.vue';
import { useCursorList } from '@/composables/useCursorList';
import ParagraphEditDialog from './ParagraphEditDialog.vue';
import ParagraphItem from './ParagraphItem.vue';
import ParagraphQuestionsDialog from './ParagraphQuestionsDialog.vue';

/** 文档正在提供检索的版本的段落，按文档内顺序，游标分页；editable 时支持段落在线增删改与关联问题维护 */
const props = withDefaults(
  defineProps<{
    kbId: string;
    documentId: string;
    editable?: boolean;
  }>(),
  { editable: false },
);

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const list = useCursorList<ParagraphOut>((cursor) =>
  listParagraphs(props.kbId, props.documentId, cursor),
);

const editOpen = ref(false);
const editingParagraph = ref<ParagraphOut | null>(null);
const questionsOpen = ref(false);
const questionsParagraph = ref<ParagraphOut | null>(null);

function openCreate(): void {
  editingParagraph.value = null;
  editOpen.value = true;
}

function openEdit(row: ParagraphOut): void {
  editingParagraph.value = row;
  editOpen.value = true;
}

function openQuestions(row: ParagraphOut): void {
  questionsParagraph.value = row;
  questionsOpen.value = true;
}

async function toggleEnabled(row: ParagraphOut, enabled: boolean): Promise<void> {
  try {
    await updateParagraph(
      { kbId: props.kbId, documentId: props.documentId, paragraphId: row.id },
      { enabled },
    );
    ElMessage.success(t(enabled ? 'kbDocuments.toast.enabled' : 'kbDocuments.toast.disabled'));
    await list.reload();
    emit('changed');
  } catch (error) {
    showProblem(error);
  }
}

async function removeRow(row: ParagraphOut): Promise<void> {
  try {
    await deleteParagraph({ kbId: props.kbId, documentId: props.documentId, paragraphId: row.id });
    ElMessage.success(t('kbDocuments.toast.deleted'));
    await list.reload();
    emit('changed');
  } catch (error) {
    showProblem(error);
  }
}

async function onSaved(): Promise<void> {
  await list.reload();
  emit('changed');
}
</script>

<template>
  <div class="paragraph-list-wrap">
    <div v-if="editable" class="paragraph-list-wrap__toolbar">
      <ElButton size="small" :icon="Plus" type="primary" plain @click="openCreate">
        {{ t('kbDocuments.actions.addParagraph') }}
      </ElButton>
    </div>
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
          <ParagraphItem
            :paragraph="row"
            :editable="editable"
            :kb-id="kbId"
            :document-id="documentId"
            @toggle-enabled="toggleEnabled(row, $event)"
            @edit="openEdit(row)"
            @questions="openQuestions(row)"
            @remove="removeRow(row)"
          />
        </template>
      </ElTableColumn>
    </CursorTable>
    <ParagraphEditDialog
      v-if="editable"
      v-model="editOpen"
      :kb-id="kbId"
      :document-id="documentId"
      :paragraph="editingParagraph"
      @saved="onSaved"
    />
    <ParagraphQuestionsDialog
      v-if="editable"
      v-model="questionsOpen"
      :kb-id="kbId"
      :document-id="documentId"
      :paragraph="questionsParagraph"
      @changed="onSaved"
    />
  </div>
</template>

<style scoped lang="scss">
.paragraph-list-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;

  &__toolbar {
    display: flex;
    justify-content: flex-end;
  }
}
</style>
