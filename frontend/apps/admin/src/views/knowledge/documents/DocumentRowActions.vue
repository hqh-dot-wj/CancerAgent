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
  reindexDocument,
  retryDocument,
} from '@/api/knowledgeDocuments';
import { showProblem } from '@/api/problem';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import { confirmed } from '@/components/common/confirm';

/**
 * 文档行的操作（要 edit，没有时由表格不渲染这一列），按状态出现：
 * 失败的「重试」；已就绪的「重建」（重新分块 / 重新解析）；删除中以外的「删除」。
 * 点击不冒泡到行，不会顺带打开详情。
 */
const props = defineProps<{
  kbId: string;
  document: Partial<DocumentOut>;
  /** 知识库开了图片理解（figure_mode 为 describe） */
  describesFigures?: boolean;
}>();

const emit = defineEmits<{
  changed: [];
}>();

type ReindexCommand = 'rechunk' | 'reparse';

const { t } = useI18n();
const running = ref(false);
const status = computed(() => props.document.status);
const deletable = computed(() => status.value !== undefined && status.value !== 'deleting');

async function run(action: (kbId: string, documentId: string) => Promise<unknown>): Promise<void> {
  const id = props.document.id;
  if (!id) {
    return;
  }
  running.value = true;
  try {
    await action(props.kbId, id);
    ElMessage.success(t('kbDocuments.toast.queued'));
    emit('changed');
  } catch (error) {
    showProblem(error);
  } finally {
    running.value = false;
  }
}

function isReindexCommand(command: unknown): command is ReindexCommand {
  return command === 'rechunk' || command === 'reparse';
}

/**
 * 重新解析可能再次调用外部 OCR、产生费用，先确认；开了图片理解时还会把图片交给视觉模型，
 * 确认框里一并写明（已识别过的沿用原描述，不再计费）。重新分块只在本地算，不确认。
 */
async function reparseConfirmed(): Promise<boolean> {
  const label = t('kbDocuments.actions.reparse');
  const named = { name: props.document.name ?? '' };
  const message = props.describesFigures
    ? t('kbDocuments.confirm.reparseFigures', named)
    : t('kbDocuments.confirm.reparse', named);
  return confirmed({ title: label, message, confirmText: label });
}

async function onReindex(command: unknown): Promise<void> {
  if (!isReindexCommand(command)) {
    return;
  }
  const reparse = command === 'reparse';
  if (reparse && !(await reparseConfirmed())) {
    return;
  }
  await run((kbId, documentId) => reindexDocument(kbId, documentId, reparse));
}

async function remove(): Promise<void> {
  await deleteDocument(props.kbId, props.document.id ?? '');
  ElMessage.success(t('kbDocuments.toast.deleted'));
  emit('changed');
}
</script>

<template>
  <div class="document-actions" @click.stop>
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
          <ElDropdownItem command="rechunk">{{ t('kbDocuments.actions.rechunk') }}</ElDropdownItem>
          <ElDropdownItem command="reparse">{{ t('kbDocuments.actions.reparse') }}</ElDropdownItem>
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
