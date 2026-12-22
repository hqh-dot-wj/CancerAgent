<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { ElMessage } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { type AgentVersionOut, restoreDraft } from '@/api/agents';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import { useDraftEditorContext } from '@/workflow/editor/context';

/**
 * 「覆盖草稿」（要 edit，调用方先判断）：确认后用这个版本覆盖草稿（agent-v1.md 12.5）。
 * 先 flush，再带草稿的 If-Match 覆盖；412 交给冲突对话框；成功后 emit restored，编辑器 reload。
 * 版本表的行、回滚被拒的弹窗、历史版本查看共用。
 */
defineOptions({ name: 'RestoreDraftAction' });

const props = withDefaults(
  defineProps<{
    agentId: string;
    version: Pick<AgentVersionOut, 'id' | 'version'>;
    /** 文字按钮（表格行内操作） */
    link?: boolean;
  }>(),
  { link: false },
);

const emit = defineEmits<{ restored: [] }>();

const ETAG_MISMATCH = 'ETAG_MISMATCH';

const { t } = useI18n();
const editor = useDraftEditorContext();

async function restore(): Promise<void> {
  // 先存掉还没存上的修改，If-Match 才是最新的；存不上（如被拒的图）也照样覆盖，正是要用版本换掉它
  await editor.flush();
  try {
    await restoreDraft(props.agentId, props.version.id, editor.meta.value?.etag);
  } catch (error) {
    if (problemCode(error) !== ETAG_MISMATCH) {
      throw error;
    }
    editor.reportConflict();
    return;
  }
  ElMessage.success(t('agentVersions.toast.restored', { version: props.version.version }));
  emit('restored');
  await editor.reload();
}
</script>

<template>
  <ConfirmAction
    :label="t('agentVersions.actions.restore')"
    :message="t('agentVersions.confirm.restore', { version: version.version })"
    type="danger"
    :link="link"
    :disabled="!editor.meta.value"
    @confirm="restore"
  />
</template>
