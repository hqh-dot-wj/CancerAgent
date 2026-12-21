<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElButton, ElTableColumn } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { listTerms, removeTerm, type TermOut } from '@/api/knowledge';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import CursorTable from '@/components/common/CursorTable.vue';
import FilterBar from '@/components/common/FilterBar.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useSessionStore } from '@/stores/session';
import { kbAllows, type KnowledgeTabProps } from '../tabs';
import TermAddDialog from './TermAddDialog.vue';

/**
 * 术语页签（要 view）：分词时整段当一个词的自定义词表。添加、删除要 edit，删除中时只读。
 * 术语只影响分词，不改知识库本身，所以不抛 changed。
 */
defineOptions({ name: 'KnowledgeTermsTab' });

const props = defineProps<KnowledgeTabProps>();

defineEmits<{ changed: [] }>();

const { t } = useI18n();
const session = useSessionStore();
const list = useCursorList((cursor) => listTerms(props.kb.id, cursor));
const adding = ref(false);

const editable = computed(() => kbAllows(props.kb, 'edit'));

/** 接口只给添加人的 id：自己显示「我」 */
function creatorName(userId: string | undefined): string {
  return userId !== undefined && userId === session.me?.user.id
    ? t('kbBases.terms.me')
    : (userId ?? '');
}

async function remove(term: TermOut): Promise<void> {
  await removeTerm(props.kb.id, term.id);
  await list.reload();
}
</script>

<template>
  <div class="kb-terms">
    <FilterBar v-if="editable">
      <template #actions>
        <ElButton type="primary" @click="adding = true">{{ t('kbBases.terms.add') }}</ElButton>
      </template>
    </FilterBar>
    <CursorTable :list="list" :empty-text="t('kbBases.terms.empty')" row-key="id">
      <ElTableColumn prop="term" :label="t('kbBases.terms.fields.term')" min-width="200" />
      <!-- @vue-generic {TermOut} -->
      <ElTableColumn :label="t('kbBases.terms.fields.createdBy')" min-width="160">
        <template #default="{ row }">{{ creatorName(row.created_by) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {TermOut} -->
      <ElTableColumn :label="t('kbBases.terms.fields.createdAt')" width="180">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {TermOut} -->
      <ElTableColumn
        v-if="editable"
        :label="t('kbBases.terms.fields.actions')"
        width="100"
        fixed="right"
      >
        <template #default="{ row }">
          <ConfirmAction
            :label="t('kbBases.terms.delete')"
            :message="t('kbBases.terms.deleteConfirm', { term: row.term })"
            type="danger"
            link
            @confirm="remove(row)"
          />
        </template>
      </ElTableColumn>
    </CursorTable>
    <TermAddDialog v-if="editable" v-model="adding" :kb-id="kb.id" @added="list.reset()" />
  </div>
</template>
