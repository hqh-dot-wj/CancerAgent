<script setup lang="ts">
import { ArrowDown } from '@element-plus/icons-vue';
import {
  ElButton,
  ElDropdown,
  ElDropdownItem,
  ElDropdownMenu,
  ElIcon,
  ElMessage,
} from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  deleteDocument,
  type DocumentOut,
  getDocument,
  refreshWebDocument,
  reindexDocument,
  retryDocument,
} from '@/api/knowledgeDocuments';
import { showProblem } from '@/api/problem';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import { confirmed } from '@/components/common/confirm';
import { downloadable, manualEditCount } from './documentFormat';
import { downloadDocument } from './downloadDocument';
import type { Translator } from './parseReportFormat';
import { isReindexCommand, type ReindexCommand, reindexConfirmMessage } from './reindexConfirm';

/**
 * 文档行的操作，按状态出现：有原文件时「下载」（要 view）；以下要 edit：网页来源在就绪/失败时
 * 「刷新网页」；失败的「重试」；已就绪的「重建」（重新分块、重新解析，确认框按手工修改数写后果，
 * 计数现取详情）；删除中以外的「删除」。
 */
const props = withDefaults(
  defineProps<{
    kbId: string;
    document: Partial<DocumentOut>;
    /** 有 edit：出现下载以外的操作 */
    editable?: boolean;
    /** 知识库开了图片理解（figure_mode 为 describe） */
    describesFigures?: boolean;
  }>(),
  { editable: true, describesFigures: false },
);

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const translator: Translator = { t: (key, named) => t(key, named) };
const running = ref(false);
const status = computed(() => props.document.status);
const deletable = computed(() => status.value !== undefined && status.value !== 'deleting');
const refreshableWeb = computed(
  () =>
    props.document.source_type === 'web' && (status.value === 'ready' || status.value === 'failed'),
);

async function busy(action: (documentId: string) => Promise<void>): Promise<void> {
  const id = props.document.id;
  if (!id || running.value) {
    return;
  }
  running.value = true;
  try {
    await action(id);
  } catch (error) {
    showProblem(error);
  } finally {
    running.value = false;
  }
}

function run(action: (kbId: string, documentId: string) => Promise<unknown>): Promise<void> {
  return busy(async (id) => {
    await action(props.kbId, id);
    ElMessage.success(t('kbDocuments.toast.queued'));
    emit('changed');
  });
}

function refreshWeb(): Promise<void> {
  return busy(async (id) => {
    const result = await refreshWebDocument(props.kbId, id);
    if (result.changed) {
      ElMessage.success(t('kbDocuments.toast.queued'));
      emit('changed');
    } else {
      ElMessage.info(t('kbDocuments.toast.webUnchanged'));
    }
  });
}

function download(): Promise<void> {
  return busy((id) => downloadDocument(props.kbId, id));
}

/** 手工修改数只在详情里有：现取一次；确认了（或不用确认）返回真 */
async function reindexConfirmed(command: ReindexCommand, documentId: string): Promise<boolean> {
  const detail = await getDocument(props.kbId, documentId);
  const context = {
    name: props.document.name ?? '',
    manual: manualEditCount(detail),
    describesFigures: props.describesFigures,
  };
  const message = reindexConfirmMessage(command, context, translator);
  if (message === undefined) {
    return true;
  }
  const label = t(`kbDocuments.actions.${command}`);
  return confirmed({ title: label, message, confirmText: label });
}

function onReindex(command: unknown): Promise<void> {
  if (!isReindexCommand(command)) {
    return Promise.resolve();
  }
  return busy(async (id) => {
    if (!(await reindexConfirmed(command, id))) {
      return;
    }
    await reindexDocument(props.kbId, id, command === 'reparse');
    ElMessage.success(t('kbDocuments.toast.queued'));
    emit('changed');
  });
}

async function remove(): Promise<void> {
  await deleteDocument(props.kbId, props.document.id ?? '');
  ElMessage.success(t('kbDocuments.toast.deleted'));
  emit('changed');
}
</script>

<template>
  <div class="document-actions" @click.stop>
    <ElButton v-if="downloadable(status)" link type="primary" :disabled="running" @click="download">
      {{ t('kbDocuments.actions.download') }}
    </ElButton>
    <template v-if="editable">
      <ElButton v-if="refreshableWeb" link type="primary" :loading="running" @click="refreshWeb">
        {{ t('kbDocuments.actions.refreshWeb') }}
      </ElButton>
      <ElButton
        v-if="status === 'failed'"
        link
        type="primary"
        :loading="running"
        @click="run(retryDocument)"
      >
        {{ t('kbDocuments.actions.retry') }}
      </ElButton>
      <ElDropdown v-if="status === 'ready'" trigger="click" @command="onReindex">
        <ElButton link type="primary" :loading="running">
          {{ t('kbDocuments.actions.reindex') }}
          <ElIcon class="el-icon--right"><ArrowDown /></ElIcon>
        </ElButton>
        <template #dropdown>
          <ElDropdownMenu>
            <ElDropdownItem command="rechunk">
              {{ t('kbDocuments.actions.rechunk') }}
            </ElDropdownItem>
            <ElDropdownItem command="reparse">
              {{ t('kbDocuments.actions.reparse') }}
            </ElDropdownItem>
          </ElDropdownMenu>
        </template>
      </ElDropdown>
      <ConfirmAction
        v-if="deletable"
        :label="t('kbDocuments.actions.delete')"
        :message="t('kbDocuments.confirm.delete', { name: document.name ?? '' })"
        type="danger"
        link
        @confirm="remove"
      />
    </template>
  </div>
</template>

<style scoped lang="scss">
.document-actions {
  display: inline-flex;
  gap: 12px;
  align-items: center;

  // ElButton 相邻时自带左外边距，这里统一用 gap
  :deep(.el-button + .el-button) {
    margin-left: 0;
  }
}
</style>
