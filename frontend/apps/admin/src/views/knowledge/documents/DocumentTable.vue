<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElTableColumn } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { DocumentOut } from '@/api/knowledgeDocuments';
import CursorTable from '@/components/common/CursorTable.vue';
import type { CursorList } from '@/composables/useCursorList';
import DocumentEnabledSwitch from './DocumentEnabledSwitch.vue';
import DocumentRowActions from './DocumentRowActions.vue';
import DocumentStatusTag from './DocumentStatusTag.vue';
import DocumentWarnings from './DocumentWarnings.vue';
import { formatSize } from './documentFormat';

/** 文档表：点行打开详情抽屉；状态后面有告警时跟一个告警图标；有 edit 时可启停、并出现操作列 */
defineProps<{
  kbId: string;
  list: CursorList<DocumentOut>;
  editable: boolean;
  /** 知识库开了图片理解：重新解析的确认框要提到视觉模型的费用 */
  describesFigures: boolean;
}>();

const emit = defineEmits<{
  open: [documentId: string];
  /** 行上的操作成功了，要刷新本页和知识库读数 */
  changed: [];
}>();

const { t } = useI18n();
</script>

<template>
  <div class="document-table">
    <CursorTable
      :list="list"
      :empty-text="t('kbDocuments.empty')"
      row-key="id"
      @row-click="(row: DocumentOut) => emit('open', row.id)"
    >
      <!-- @vue-generic {DocumentOut} -->
      <ElTableColumn :label="t('kbDocuments.fields.name')" min-width="240" show-overflow-tooltip>
        <template #default="{ row }">{{ row.name }}</template>
      </ElTableColumn>
      <!-- @vue-generic {DocumentOut} -->
      <ElTableColumn :label="t('kbDocuments.fields.status')" min-width="150">
        <template #default="{ row }">
          <span class="document-table__status">
            <DocumentStatusTag :document="row" />
            <DocumentWarnings :warnings="row.warnings" />
          </span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {DocumentOut} -->
      <ElTableColumn :label="t('kbDocuments.fields.enabled')" width="90">
        <template #default="{ row }">
          <DocumentEnabledSwitch
            :kb-id="kbId"
            :document="row"
            :editable="editable"
            @changed="emit('changed')"
          />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {DocumentOut} -->
      <ElTableColumn :label="t('kbDocuments.fields.pages')" width="80" align="right">
        <template #default="{ row }">{{ row.page_count ?? EMPTY_VALUE }}</template>
      </ElTableColumn>
      <!-- @vue-generic {DocumentOut} -->
      <ElTableColumn :label="t('kbDocuments.fields.size')" width="110" align="right">
        <template #default="{ row }">{{ formatSize(row.size_bytes) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {DocumentOut} -->
      <ElTableColumn :label="t('kbDocuments.fields.updatedAt')" width="180">
        <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {DocumentOut} -->
      <ElTableColumn
        v-if="editable"
        :label="t('kbDocuments.fields.actions')"
        width="180"
        fixed="right"
      >
        <template #default="{ row }">
          <DocumentRowActions
            :kb-id="kbId"
            :document="row"
            :describes-figures="describesFigures"
            @changed="emit('changed')"
          />
        </template>
      </ElTableColumn>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.document-table {
  :deep(.el-table__row) {
    cursor: pointer;
  }

  &__status {
    display: inline-flex;
    gap: 6px;
    align-items: center;
  }
}
</style>
