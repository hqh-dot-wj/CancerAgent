<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElButton, ElInput, ElTableColumn, ElTag } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { listTerms, removeTerm, type TermOut } from '@/api/knowledge';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import CursorTable from '@/components/common/CursorTable.vue';
import FilterBar from '@/components/common/FilterBar.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useDebounced } from '@/composables/useDebounced';
import { useUserNames } from '@/composables/useUserNames';
import { useSessionStore } from '@/stores/session';
import { MAX_TERM_CHARS } from '../limits';
import { kbAllows, type KnowledgeTabProps } from '../tabs';
import TermAddDialog from './TermAddDialog.vue';
import TermSynonymsDialog from './TermSynonymsDialog.vue';

/**
 * 术语页签（要 view）：分词时整段当一个词的自定义词表，可附带双向查询同义词。
 * 搜索按主词或任一同义词匹配（后端 q）；添加人显示姓名，自己显示「我」。
 * 添加、编辑同义词、删除要 edit，删除中时只读。
 */
defineOptions({ name: 'KnowledgeTermsTab' });

const props = defineProps<KnowledgeTabProps>();

defineEmits<{ changed: [] }>();

const { t } = useI18n();
const session = useSessionStore();
const keyword = ref('');
const q = ref('');
const search = useDebounced((value: string) => {
  q.value = value.trim();
});
const list = useCursorList((cursor) => listTerms(props.kb.id, cursor, { q: q.value }));
const { nameOf } = useUserNames(() =>
  list.items.map((row) => row.created_by).filter((id) => id !== session.me?.user.id),
);
const adding = ref(false);
const editingSynonyms = ref(false);
const activeTerm = ref<TermOut | null>(null);

const editable = computed(() => kbAllows(props.kb, 'edit'));

watch(q, () => void list.reset());

/** 接口只给添加人的 id：自己显示「我」，别人显示姓名（查不到时显示 id） */
function creatorName(userId: string | undefined): string {
  return userId !== undefined && userId === session.me?.user.id
    ? t('kbBases.terms.me')
    : nameOf(userId);
}

function openSynonyms(row: TermOut): void {
  activeTerm.value = row;
  editingSynonyms.value = true;
}

async function remove(term: TermOut): Promise<void> {
  await removeTerm(props.kb.id, term.id);
  await list.reload();
}
</script>

<template>
  <div class="kb-terms">
    <FilterBar>
      <ElInput
        v-model="keyword"
        :placeholder="t('kbBases.terms.search')"
        :aria-label="t('kbBases.terms.search')"
        :maxlength="MAX_TERM_CHARS"
        clearable
        @input="search.schedule"
        @change="search.flush"
        @clear="search.flush('')"
      />
      <template v-if="editable" #actions>
        <ElButton type="primary" @click="adding = true">{{ t('kbBases.terms.add') }}</ElButton>
      </template>
    </FilterBar>
    <CursorTable :list="list" :empty-text="t('kbBases.terms.empty')" row-key="id">
      <ElTableColumn prop="term" :label="t('kbBases.terms.fields.term')" min-width="180" />
      <!-- @vue-generic {TermOut} -->
      <ElTableColumn :label="t('kbBases.terms.fields.synonyms')" min-width="220">
        <template #default="{ row }">
          <div v-if="(row.synonyms ?? []).length > 0" class="kb-term-synonyms">
            <ElTag v-for="item in row.synonyms" :key="item" size="small" type="info">
              {{ item }}
            </ElTag>
          </div>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {TermOut} -->
      <ElTableColumn :label="t('kbBases.terms.fields.createdBy')" min-width="140">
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
        width="150"
        fixed="right"
      >
        <template #default="{ row }">
          <ElButton link type="primary" @click="openSynonyms(row)">
            {{ t('kbBases.terms.editSynonyms') }}
          </ElButton>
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
    <TermSynonymsDialog
      v-if="editable"
      v-model="editingSynonyms"
      :kb-id="kb.id"
      :term="activeTerm"
      @saved="list.reload()"
    />
  </div>
</template>

<style scoped>
.kb-term-synonyms {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
</style>
