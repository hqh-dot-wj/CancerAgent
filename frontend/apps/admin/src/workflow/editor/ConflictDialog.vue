<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElButton, ElDialog } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useConflict } from './conflict';

/**
 * 草稿冲突对话框（admin-agent-v1.md 第 3.2 节）：412 时弹出，「载入最新」或「仍然保存」。
 * 详情页在 useDraftEditor 之下挂一个，状态从 useDraftEditor 一起 provide 的冲突状态取；
 * 没有（测试里换成了假编辑器）时什么都不渲染。
 *
 * 不能直接关掉：不选的话自动保存一直停着，本地修改既存不上也没丢，比两种选择都糟。
 * 最后保存的人用接口带的 UserBrief 显示姓名，不再经 useUserNames 查。
 */
defineOptions({ name: 'ConflictDialog' });

const { t } = useI18n();
const conflict = useConflict();

const visible = computed(() => conflict?.visible.value ?? false);
const busy = computed(() => conflict?.busy.value ?? null);

const body = computed(() => {
  const user = conflict?.savedBy.value;
  const at = conflict?.savedAt.value;
  if (user && at) {
    return t('agentEditor.conflict.savedBy', { name: user.display_name, time: formatDateTime(at) });
  }
  return at
    ? t('agentEditor.conflict.savedAt', { time: formatDateTime(at) })
    : t('agentEditor.conflict.savedElsewhere');
});

function overwrite(): void {
  void conflict?.overwrite();
}

function loadLatest(): void {
  void conflict?.loadLatest();
}
</script>

<template>
  <ElDialog
    v-if="conflict"
    :model-value="visible"
    :title="t('agentEditor.conflict.title')"
    width="440px"
    :show-close="false"
    :close-on-click-modal="false"
    :close-on-press-escape="false"
    class="conflict-dialog"
  >
    <p class="conflict-dialog__body">{{ body }}</p>
    <template #footer>
      <p class="conflict-dialog__risk">{{ t('agentEditor.conflict.overwriteRisk') }}</p>
      <ElButton
        type="danger"
        plain
        :loading="busy === 'overwrite'"
        :disabled="busy === 'reload'"
        @click="overwrite"
      >
        {{ t('agentEditor.conflict.overwrite') }}
      </ElButton>
      <ElButton
        type="primary"
        :loading="busy === 'reload'"
        :disabled="busy === 'overwrite'"
        @click="loadLatest"
      >
        {{ t('agentEditor.conflict.loadLatest') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.conflict-dialog__body {
  margin: 0;
  line-height: 1.6;
  color: var(--ap-text-primary);
}

.conflict-dialog__risk {
  margin: 0 0 12px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--el-color-danger);
}
</style>
