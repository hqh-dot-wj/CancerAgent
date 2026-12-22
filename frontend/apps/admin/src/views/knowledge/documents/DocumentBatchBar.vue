<script setup lang="ts">
import { ElButton, ElMessage, ElTooltip } from 'element-plus';
import { computed, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  batchDocuments,
  type DocumentBatchAction,
  type DocumentBatchIn,
  type DocumentBatchOut,
  type DocumentOut,
} from '@/api/knowledgeDocuments';
import { showProblem } from '@/api/problem';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import FilterBar from '@/components/common/FilterBar.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { DOCUMENT_TAGS_MAX } from '../limits';
import DocumentBatchDialog from './DocumentBatchDialog.vue';
import {
  type BatchFailure,
  batchFailures,
  type BatchInputAction,
  selectsExactly,
  tagsOf,
} from './documentBatch';

/**
 * 勾选了文档时代替工具栏（要 edit）：启用、停用、加标签、移除标签、设有效期、删除（确认框写数量和后果）。
 * 处理完 emit done，由页签只留下没处理成的勾选；只要勾选的还是它们，这里就显示「n 个未处理」，
 * 悬停列出每个文档和原因。
 */
defineOptions({ name: 'DocumentBatchBar' });

const props = defineProps<{
  kbId: string;
  selection: readonly DocumentOut[];
}>();

const emit = defineEmits<{
  done: [result: DocumentBatchOut];
  clear: [];
}>();

const { t, te } = useI18n();
const running = ref(false);
const dialogOpen = ref(false);
const dialogAction = ref<BatchInputAction>('add_tags');
const lastFailures = shallowRef<BatchFailure[]>([]);

const existingTags = computed(() => tagsOf(props.selection));
const failures = computed(() =>
  selectsExactly(props.selection, lastFailures.value) ? lastFailures.value : [],
);

/**
 * 失败码 DOCUMENT_NOT_FOUND、DOCUMENT_STATE_CONFLICT 用 errors.<CODE>；DOCUMENT_TAG_INVALID
 * （加上后超过标签上限）有批量里更具体的说法；不认识的错误码原样显示。
 */
function reasonOf(code: string): string {
  const specific = `kbDocuments.batch.reasons.${code}`;
  if (te(specific)) {
    return t(specific, { max: DOCUMENT_TAGS_MAX });
  }
  const key = `errors.${code}`;
  return te(key) ? t(key) : code;
}

async function apply(
  action: DocumentBatchAction,
  input: Pick<DocumentBatchIn, 'tags' | 'expires_at'> = {},
): Promise<void> {
  const rows = [...props.selection];
  if (rows.length === 0 || running.value) {
    return;
  }
  running.value = true;
  try {
    const body = { document_ids: rows.map((row) => row.id), action, ...input };
    const result = await batchDocuments(props.kbId, body);
    lastFailures.value = batchFailures(result, rows);
    if (result.succeeded.length > 0) {
      ElMessage.success(t('kbDocuments.batch.done', { n: result.succeeded.length }));
    }
    dialogOpen.value = false;
    emit('done', result);
  } catch (error) {
    showProblem(error);
  } finally {
    running.value = false;
  }
}

function openDialog(action: BatchInputAction): void {
  dialogAction.value = action;
  dialogOpen.value = true;
}
</script>

<template>
  <FilterBar class="batch-bar">
    <span class="batch-bar__count">
      {{ t('kbDocuments.batch.selected', { n: selection.length }) }}
    </span>
    <ElTooltip v-if="failures.length > 0" placement="bottom" popper-class="batch-bar__tooltip">
      <template #content>
        <p v-for="item in failures" :key="item.id" class="batch-bar__failure">
          {{ t('kbDocuments.batch.failedItem', { name: item.name, reason: reasonOf(item.code) }) }}
        </p>
      </template>
      <span class="batch-bar__failed" tabindex="0">
        <StatusTag tone="warning" :label="t('kbDocuments.batch.failed', { n: failures.length })" />
      </span>
    </ElTooltip>
    <ElButton link type="primary" @click="emit('clear')">{{
      t('kbDocuments.batch.clear')
    }}</ElButton>
    <template #actions>
      <ElButton :disabled="running" @click="apply('enable')">
        {{ t('kbDocuments.batch.enable') }}
      </ElButton>
      <ElButton :disabled="running" @click="apply('disable')">
        {{ t('kbDocuments.batch.disable') }}
      </ElButton>
      <ElButton :disabled="running" @click="openDialog('add_tags')">
        {{ t('kbDocuments.batch.addTags') }}
      </ElButton>
      <ElButton :disabled="running || existingTags.length === 0" @click="openDialog('remove_tags')">
        {{ t('kbDocuments.batch.removeTags') }}
      </ElButton>
      <ElButton :disabled="running" @click="openDialog('set_expires')">
        {{ t('kbDocuments.batch.setExpires') }}
      </ElButton>
      <ConfirmAction
        :label="t('kbDocuments.batch.delete')"
        :message="t('kbDocuments.batch.deleteConfirm', { n: selection.length })"
        type="danger"
        :disabled="running"
        @confirm="apply('delete')"
      />
    </template>
  </FilterBar>
  <DocumentBatchDialog
    v-model="dialogOpen"
    :action="dialogAction"
    :existing-tags="existingTags"
    :submitting="running"
    @submit="apply(dialogAction, $event)"
  />
</template>

<style scoped lang="scss">
.batch-bar {
  &__count {
    font-size: 14px;
    color: var(--ap-text-primary);
  }

  &__failed {
    display: inline-flex;
    cursor: help;
  }
}

:global(.batch-bar__tooltip) {
  max-width: 360px;
}

.batch-bar__failure {
  margin: 0;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
</style>
