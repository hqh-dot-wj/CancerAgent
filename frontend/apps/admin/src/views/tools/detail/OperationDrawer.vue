<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElButton, ElDrawer, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type CatalogOperationOut, getToolOperation, type OperationDetailOut } from '@/api/tools';
import EmptyState from '@/components/common/EmptyState.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { toolProblemText } from '../problems';
import { reviewable } from '../toolStatus';
import ApproveDialog from './ApproveDialog.vue';
import OperationDefinition from './OperationDefinition.vue';
import OperationDiff from './OperationDiff.vue';
import { definitionDiff } from './operationDiff';
import OperationStateTag from './OperationStateTag.vue';
import type { OperationRow } from './useOperations';

/**
 * 操作的抽屉（toolhub-v1.md 3.5、12.4）：完整定义。有 tool.manage 时拉单个操作的详情，待复核的
 * 先列出和已复核定义的差异（新出现的没有），底部「通过」打开确认弹窗；只有 tool.read 时用表格里的那一行。
 */
defineOptions({ name: 'OperationDrawer' });

const props = defineProps<{
  toolId: string;
  /** 打开的那一行；undefined 时关闭 */
  row?: OperationRow;
  manageable: boolean;
}>();

const emit = defineEmits<{
  close: [];
  approved: [operation: CatalogOperationOut];
}>();

const { t } = useI18n();
const detail = shallowRef<OperationDetailOut>();
const load = useLatestLoad();
const approving = ref(false);

const visible = computed({
  get: () => props.row !== undefined,
  set: (open: boolean) => {
    if (!open) {
      emit('close');
    }
  },
});
const definition = computed(() => detail.value?.current_definition ?? rowDefinition(props.row));
const canApprove = computed(() => props.manageable && reviewable(detail.value?.review_status));
const changes = computed(() =>
  detail.value?.approved_definition && reviewable(detail.value.review_status)
    ? definitionDiff(detail.value.approved_definition, detail.value.current_definition)
    : [],
);

function rowDefinition(row: OperationRow | undefined) {
  return row && { ...row, annotations: null };
}

function reload(): Promise<void> {
  const name = props.row?.operation;
  if (!props.manageable || name === undefined) {
    return Promise.resolve();
  }
  return load.run(
    (signal) => getToolOperation(props.toolId, name, signal),
    (next) => (detail.value = next),
  );
}

/** 通过后状态变了：重新拉详情（差异和「通过」随之消失） */
function onApproved(operation: CatalogOperationOut): void {
  emit('approved', operation);
  void reload();
}

watch(
  () => props.row?.operation,
  () => {
    detail.value = undefined;
    void reload();
  },
  { immediate: true },
);
</script>

<template>
  <ElDrawer v-model="visible" size="720px" append-to-body>
    <template #header="{ titleId }">
      <div class="operation-drawer__title">
        <h2 :id="titleId" class="operation-drawer__name">{{ row?.operation ?? '' }}</h2>
        <OperationStateTag
          :review-status="detail?.review_status ?? row?.review_status"
          :enabled="detail?.enabled ?? row?.enabled"
        />
      </div>
    </template>
    <div v-loading="load.loading" class="operation-drawer">
      <EmptyState v-if="load.failed" :text="toolProblemText(load.error)">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
      <template v-else-if="definition && (detail || !manageable)">
        <section v-if="changes.length > 0" class="operation-drawer__section">
          <h3 class="operation-drawer__heading">{{ t('tools.operations.changes') }}</h3>
          <div v-for="change in changes" :key="change.section" class="operation-drawer__change">
            <span class="operation-drawer__label">
              {{ t(`tools.operations.sections.${change.section}`) }}
            </span>
            <OperationDiff :lines="change.lines" />
          </div>
        </section>
        <section class="operation-drawer__section">
          <h3 v-if="changes.length > 0" class="operation-drawer__heading">
            {{ t('tools.operations.definition') }}
          </h3>
          <OperationDefinition
            :definition="definition"
            :warnings="detail?.warnings ?? row?.warnings ?? []"
          />
        </section>
        <dl v-if="detail" class="operation-drawer__meta">
          <dt>{{ t('tools.operations.firstSeen') }}</dt>
          <dd>{{ formatDateTime(detail.first_seen_at) }}</dd>
          <dt>{{ t('tools.operations.lastSeen') }}</dt>
          <dd>{{ formatDateTime(detail.last_seen_at) }}</dd>
          <dt>{{ t('tools.operations.approvedAt') }}</dt>
          <dd>{{ formatDateTime(detail.approved_at) }}</dd>
        </dl>
      </template>
    </div>
    <template v-if="canApprove" #footer>
      <ElButton type="primary" @click="approving = true">
        {{ t('tools.operations.approve') }}
      </ElButton>
    </template>
  </ElDrawer>
  <ApproveDialog
    v-if="detail && canApprove"
    v-model="approving"
    :tool-id="toolId"
    :detail="detail"
    @approved="onApproved"
    @stale="reload"
  />
</template>

<style scoped lang="scss">
.operation-drawer {
  display: flex;
  flex-direction: column;
  gap: 20px;
  min-height: 120px;

  &__title {
    display: flex;
    flex: 1;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }

  &__name {
    margin: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 16px;
    font-weight: 600;
    white-space: nowrap;
  }

  &__section {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }

  &__heading {
    margin: 0;
    font-size: 14px;
    font-weight: 600;
  }

  &__change {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  &__label {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__meta {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 6px 16px;
    margin: 0;
    font-size: 13px;

    dt {
      color: var(--ap-text-secondary);
    }

    dd {
      margin: 0;
    }
  }
}
</style>
