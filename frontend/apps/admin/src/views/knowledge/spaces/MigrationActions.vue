<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { ElButton, ElMessage } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  cancelMigration,
  type MigrationOut,
  retireMigration,
  retryMigration,
  rollbackMigration,
  switchMigration,
} from '@/api/knowledgeSpaces';
import { showProblem } from '@/api/problem';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import { useModelCatalog } from '@/components/model';
import { migrationActions, retainedSpaceId } from './migrationRules';

/**
 * 一行迁移的操作，按状态出现（规则见 migrationRules.migrationActions）；调用方先判断 edit。
 * 切换：评测不达标时直接要理由（emit force）；后端回 409 EVAL_FORCE_REASON_REQUIRED 时同样 emit force。
 * 操作成功、失败都 emit acted，由列表重新加载：失败多半是状态已经变了（别人操作过、退回了回填）。
 */
const props = defineProps<{
  kbId: string;
  migration: MigrationOut;
}>();

const emit = defineEmits<{
  force: [migration: MigrationOut];
  acted: [];
}>();

type MigrationCall = (kbId: string, migrationId: string) => Promise<MigrationOut>;

const FORCE_REASON_REQUIRED = 'EVAL_FORCE_REASON_REQUIRED';

const { t } = useI18n();
const catalog = useModelCatalog();
const retrying = ref(false);

const actions = computed(() => new Set(migrationActions(props.migration.status)));
const needsReason = computed(() => props.migration.eval_passed === false);
const fromName = computed(() => catalog.spaceLabel(props.migration.from_space_id));
const toName = computed(() => catalog.spaceLabel(props.migration.to_space_id));
const retireMessage = computed(() => {
  const name = catalog.spaceLabel(retainedSpaceId(props.migration));
  const key =
    props.migration.status === 'rolled_back'
      ? 'kbSpaces.confirm.retireRolledBack'
      : 'kbSpaces.confirm.retire';
  return t(key, { name });
});

async function act(call: MigrationCall, toastKey: string): Promise<void> {
  try {
    await call(props.kbId, props.migration.id);
    ElMessage.success(t(toastKey));
  } finally {
    emit('acted');
  }
}

function onSwitchError(error: unknown): void {
  if (problemCode(error) === FORCE_REASON_REQUIRED) {
    emit('force', props.migration);
    return;
  }
  showProblem(error);
}

async function retry(): Promise<void> {
  retrying.value = true;
  try {
    await act(retryMigration, 'kbSpaces.toast.retried');
  } catch (error) {
    showProblem(error);
  } finally {
    retrying.value = false;
  }
}
</script>

<template>
  <div class="migration-actions">
    <template v-if="actions.has('switch')">
      <ElButton v-if="needsReason" link type="primary" @click="emit('force', migration)">
        {{ t('kbSpaces.actions.switch') }}
      </ElButton>
      <ConfirmAction
        v-else
        :label="t('kbSpaces.actions.switch')"
        :message="t('kbSpaces.confirm.switch', { name: toName })"
        type="primary"
        link
        @confirm="act(switchMigration, 'kbSpaces.toast.switched')"
        @error="onSwitchError"
      />
    </template>
    <ConfirmAction
      v-if="actions.has('rollback')"
      :label="t('kbSpaces.actions.rollback')"
      :message="t('kbSpaces.confirm.rollback', { name: fromName })"
      type="primary"
      link
      @confirm="act(rollbackMigration, 'kbSpaces.toast.rolledBack')"
    />
    <ConfirmAction
      v-if="actions.has('retire')"
      :label="t('kbSpaces.actions.retire')"
      :message="retireMessage"
      type="danger"
      link
      @confirm="act(retireMigration, 'kbSpaces.toast.retired')"
    />
    <ElButton v-if="actions.has('retry')" link type="primary" :loading="retrying" @click="retry">
      {{ t('kbSpaces.actions.retry') }}
    </ElButton>
    <ConfirmAction
      v-if="actions.has('cancel')"
      :label="t('kbSpaces.actions.cancel')"
      :title="t('kbSpaces.confirm.cancelTitle')"
      :confirm-text="t('kbSpaces.confirm.cancelTitle')"
      :message="t('kbSpaces.confirm.cancel', { name: toName })"
      type="danger"
      link
      @confirm="act(cancelMigration, 'kbSpaces.toast.canceled')"
    />
  </div>
</template>

<style scoped lang="scss">
.migration-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;

  // ElButton 相邻时自带左外边距，这里统一用 gap
  :deep(.el-button + .el-button) {
    margin-left: 0;
  }
}
</style>
