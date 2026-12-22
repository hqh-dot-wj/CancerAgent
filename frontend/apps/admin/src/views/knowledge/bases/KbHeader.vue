<script setup lang="ts">
import { ElMessage } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { deleteKnowledgeBase, type KnowledgeBaseOut } from '@/api/knowledge';
import type { DocumentStatus } from '@/api/knowledgeDocuments';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { kbAllows } from '../tabs';
import KbReadouts from './KbReadouts.vue';

/**
 * 详情页头：标题是知识库名称，右侧「删除」（要 delete，删除中时不出现）；下一行是读数（KbReadouts）。
 */
defineOptions({ name: 'KbHeader' });

const props = defineProps<{
  kb: KnowledgeBaseOut;
}>();

const emit = defineEmits<{
  deleted: [];
  showDocuments: [status: DocumentStatus];
}>();

const { t } = useI18n();

const deletable = computed(() => kbAllows(props.kb, 'delete'));

async function remove(): Promise<void> {
  await deleteKnowledgeBase(props.kb.id);
  ElMessage.success(t('kbBases.deleteQueued'));
  emit('deleted');
}
</script>

<template>
  <PageHeader :title="kb.name">
    <template v-if="deletable" #actions>
      <ConfirmAction
        :label="t('kbBases.delete')"
        :message="t('kbBases.deleteConfirm', { name: kb.name })"
        type="danger"
        @confirm="remove"
      />
    </template>
  </PageHeader>
  <KbReadouts :kb="kb" @show-documents="emit('showDocuments', $event)" />
</template>
