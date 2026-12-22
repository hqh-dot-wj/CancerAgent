<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElButton, ElTableColumn } from 'element-plus';
import { computed, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { deleteEvalCase, EVAL_CASES_MAX, type EvalCaseOut } from '@/api/knowledgeRetrieval';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import CursorTable from '@/components/common/CursorTable.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import type { CursorList } from '@/composables/useCursorList';
import { kbAllows } from '../tabs';
import EvalCaseDialog from './EvalCaseDialog.vue';
import EvalSynthesizeDialog from './EvalSynthesizeDialog.vue';
import { usePersonName } from './evalText';
import ExpectedParagraphs from './ExpectedParagraphs.vue';

/**
 * 评测集：用例表格（期望段落写文档名和标题路径、摘要，创建人显示姓名）；
 * 有 edit 时可以 AI 抽样合成、新建（到上限不可点）、编辑、删除
 */
const props = defineProps<{
  kb: KnowledgeBaseOut;
  cases: CursorList<EvalCaseOut>;
}>();

const { t } = useI18n();
const editable = computed(() => kbAllows(props.kb, 'edit'));
const full = computed(() => props.cases.total >= EVAL_CASES_MAX);
const remainingQuota = computed(() => Math.max(0, EVAL_CASES_MAX - props.cases.total));
const dialogOpen = ref(false);
const synthesizeOpen = ref(false);
const editing = shallowRef<EvalCaseOut>();
const personName = usePersonName(() => props.cases.items.map((row) => row.created_by));

function staleCount(row: Partial<EvalCaseOut>): number {
  return row.stale_paragraph_ids?.length ?? 0;
}

function openCreate(): void {
  editing.value = undefined;
  dialogOpen.value = true;
}

function openEdit(row: EvalCaseOut): void {
  editing.value = row;
  dialogOpen.value = true;
}

function onSaved(): void {
  void (editing.value ? props.cases.reload() : props.cases.reset());
}

async function remove(row: EvalCaseOut): Promise<void> {
  await deleteEvalCase(props.kb.id, row.id);
  await props.cases.reload();
}
</script>

<template>
  <section class="eval-cases">
    <header class="eval-cases__head">
      <h3 class="eval-cases__title">{{ t('kbRetrieval.cases.title') }}</h3>
      <div v-if="editable" class="eval-cases__actions">
        <span v-if="full" class="eval-cases__limit">{{ t('kbRetrieval.cases.limitReached') }}</span>
        <ElButton plain :disabled="full" @click="synthesizeOpen = true">
          {{ t('kbRetrieval.cases.synthesize') }}
        </ElButton>
        <ElButton type="primary" :disabled="full" @click="openCreate">
          {{ t('kbRetrieval.cases.create') }}
        </ElButton>
      </div>
    </header>
    <CursorTable :list="cases" :empty-text="t('kbRetrieval.cases.empty')" row-key="id">
      <!-- @vue-generic {EvalCaseOut} -->
      <ElTableColumn :label="t('kbRetrieval.cases.question')" min-width="220">
        <template #default="{ row }">{{ row.question }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalCaseOut} -->
      <ElTableColumn :label="t('kbRetrieval.cases.paragraphs')" min-width="280">
        <template #default="{ row }">
          <ExpectedParagraphs :paragraphs="row.expected_paragraphs ?? []" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {EvalCaseOut} -->
      <ElTableColumn :label="t('kbRetrieval.cases.staleCount')" width="100">
        <template #default="{ row }">
          <StatusTag v-if="staleCount(row) > 0" tone="warning" :label="String(staleCount(row))" />
          <template v-else>0</template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {EvalCaseOut} -->
      <ElTableColumn :label="t('kbRetrieval.cases.createdBy')" min-width="110">
        <template #default="{ row }">{{ personName(row.created_by) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalCaseOut} -->
      <ElTableColumn :label="t('kbRetrieval.cases.updatedAt')" width="180">
        <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalCaseOut} -->
      <ElTableColumn
        v-if="editable"
        :label="t('kbRetrieval.cases.actions')"
        width="140"
        fixed="right"
      >
        <template #default="{ row }">
          <ElButton link type="primary" @click="openEdit(row)">
            {{ t('kbRetrieval.cases.edit') }}
          </ElButton>
          <ConfirmAction
            :label="t('kbRetrieval.cases.delete')"
            :message="t('kbRetrieval.cases.deleteConfirm')"
            type="danger"
            link
            @confirm="remove(row)"
          />
        </template>
      </ElTableColumn>
    </CursorTable>
    <EvalCaseDialog
      v-if="editable"
      v-model="dialogOpen"
      :kb-id="kb.id"
      :eval-case="editing"
      @saved="onSaved"
    />
    <EvalSynthesizeDialog
      v-if="editable"
      v-model="synthesizeOpen"
      :kb-id="kb.id"
      :remaining-quota="remainingQuota"
      @saved="cases.reset()"
    />
  </section>
</template>

<style scoped lang="scss">
.eval-cases {
  display: flex;
  flex-direction: column;
  gap: 16px;

  &__head {
    display: flex;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
  }

  &__title {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__actions {
    display: flex;
    gap: 12px;
    align-items: center;
  }

  &__limit {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }
}
</style>
