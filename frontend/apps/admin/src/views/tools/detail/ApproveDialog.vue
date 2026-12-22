<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { ElButton, ElDialog, ElForm, ElFormItem, ElMessage, ElSwitch } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  approveToolOperation,
  type CatalogOperationOut,
  type OperationDetailOut,
} from '@/api/tools';
import { showToolProblem, toolProblemText } from '../problems';
import OperationDiff from './OperationDiff.vue';
import { descriptionDiff } from './operationDiff';

/**
 * 复核通过的确认（toolhub-v1.md 3.5、12.4）：再展示一遍描述的差异，选「有副作用」「启用」后通过。
 * 提交当前定义的哈希；定义在这期间又变了时 409 OPERATION_CHANGED，关掉弹窗并 emit stale，抽屉重新拉。
 * 标成没有副作用时按钮旁提示「调用前不再询问用户」。
 */
defineOptions({ name: 'ApproveDialog' });

const props = defineProps<{
  toolId: string;
  detail: OperationDetailOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  approved: [operation: CatalogOperationOut];
  stale: [];
}>();

const STALE = 'OPERATION_CHANGED';

const { t } = useI18n();
const sideEffect = ref(true);
const enabled = ref(true);
const submitting = ref(false);
const submitError = ref('');
const lines = computed(() =>
  descriptionDiff(props.detail.approved_definition, props.detail.current_definition),
);
const changed = computed(() => lines.value.some((line) => line.kind !== 'same'));

watch(
  visible,
  (open) => {
    if (open) {
      sideEffect.value = props.detail.side_effect;
      enabled.value = true;
      submitError.value = '';
    }
  },
  { immediate: true },
);

function onError(error: unknown): void {
  if (problemCode(error) === STALE) {
    showToolProblem(error);
    visible.value = false;
    emit('stale');
    return;
  }
  submitError.value = toolProblemText(error);
}

async function submit(): Promise<void> {
  if (submitting.value) {
    return;
  }
  submitting.value = true;
  submitError.value = '';
  try {
    const body = {
      definition_hash: props.detail.current_hash,
      side_effect: sideEffect.value,
      enabled: enabled.value,
    };
    const result = await approveToolOperation(props.toolId, props.detail.operation, body);
    ElMessage.success(t('tools.toast.approved'));
    visible.value = false;
    emit('approved', result);
  } catch (error) {
    onError(error);
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    class="approve-dialog"
    :title="t('tools.operations.approveTitle', { name: detail.operation })"
    width="640px"
    append-to-body
  >
    <OperationDiff v-if="changed" class="approve-dialog__diff" :lines="lines" />
    <p v-else class="approve-dialog__unchanged">{{ t('tools.operations.descriptionUnchanged') }}</p>
    <ElForm class="approve-dialog__form" inline>
      <ElFormItem :label="t('tools.operations.columns.sideEffect')">
        <ElSwitch v-model="sideEffect" name="side_effect" />
      </ElFormItem>
      <ElFormItem :label="t('tools.operations.columns.enabled')">
        <ElSwitch v-model="enabled" name="enabled" />
      </ElFormItem>
    </ElForm>
    <template #footer>
      <div class="approve-dialog__footer">
        <span v-if="submitError" class="approve-dialog__error" role="alert">{{ submitError }}</span>
        <span v-else-if="enabled && !sideEffect" class="approve-dialog__hint">
          {{ t('tools.operations.noSideEffectConfirm', { name: detail.operation }) }}
        </span>
        <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
        <ElButton type="primary" :loading="submitting" @click="submit">
          {{ t('tools.operations.approve') }}
        </ElButton>
      </div>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.approve-dialog {
  &__diff {
    max-height: 360px;
  }

  &__unchanged {
    margin: 0;
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__form {
    margin-top: 16px;
  }

  &__footer {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: flex-end;
  }

  &__hint {
    margin-right: 4px;
    font-size: 13px;
    line-height: 1.5;
    color: var(--el-color-warning-dark-2);
  }

  &__error {
    flex: 1;
    font-size: 13px;
    line-height: 1.5;
    color: var(--el-color-danger);
    text-align: left;
  }
}
</style>
