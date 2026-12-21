<script setup lang="ts">
import { ElMessage } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { deleteKnowledgeBase, type KnowledgeBaseOut } from '@/api/knowledge';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useModelCatalog } from '@/components/model/useModelCatalog';
import { kbAllows } from '../tabs';

/**
 * 详情页头：标题是知识库名称，右侧「删除」（要 delete，删除中时不出现）；
 * 下一行读数：文档、分块、向量空间，删除中时最前面标「删除中」。
 */
defineOptions({ name: 'KbHeader' });

const props = defineProps<{
  kb: KnowledgeBaseOut;
}>();

const emit = defineEmits<{
  deleted: [];
}>();

const { t } = useI18n();
const catalog = useModelCatalog();

const deletable = computed(() => kbAllows(props.kb, 'delete'));
const deleting = computed(() => props.kb.status === 'deleting');
const readings = computed(() => [
  { key: 'documents', label: t('kbBases.fields.documents'), value: props.kb.document_count },
  { key: 'chunks', label: t('kbBases.fields.chunks'), value: props.kb.chunk_count },
  { key: 'space', label: t('kbBases.fields.space'), value: catalog.spaceLabel(props.kb.space_id) },
]);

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
  <div class="kb-header__readings">
    <StatusTag v-if="deleting" tone="warning" :label="t('knowledge.baseStatus.deleting')" />
    <span v-for="item in readings" :key="item.key" class="kb-header__reading">
      <span class="kb-header__label">{{ item.label }}</span>
      <span class="kb-header__value">{{ item.value }}</span>
    </span>
  </div>
</template>

<style scoped lang="scss">
.kb-header {
  &__readings {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 24px;
    align-items: center;
    margin: -8px 0 16px;
  }

  &__reading {
    display: flex;
    gap: 6px;
    align-items: baseline;
  }

  &__label {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__value {
    font-size: 14px;
    font-weight: 500;
    color: var(--ap-text-primary);
  }
}
</style>
