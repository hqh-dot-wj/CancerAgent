<script setup lang="ts">
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElMessage } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SearchableSubjectType, SubjectOut } from '@/api/directory';
import { problemMessage } from '@/api/problem';
import { deleteUser, type UserOut } from '@/api/users';
import SubjectPicker from '@/components/iam/SubjectPicker.vue';
import type { SubjectRef } from '@/components/iam/subject';
import { searchTransferTargets } from './transferTargets';
import { afterDeleteFailure, canSubmitDelete, type DeleteState } from './userRules';

const USERS_ONLY: SearchableSubjectType[] = ['user'];

/**
 * 删除用户（不可恢复）：可以先选「转移给」谁接收名下资源。没选人而后端回 409 TRANSFER_REQUIRED 时，
 * 显示后端 detail（各类资源的数量），选了人才能再提交。候选人走用户列表接口，不要求 iam.directory.read。
 */
const props = defineProps<{
  user: UserOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  deleted: [];
}>();

const { t } = useI18n();
const transferTo = ref<SubjectOut[]>([]);
const transferRequired = ref(false);
const error = ref('');
const submitting = ref(false);

const exclude = computed<SubjectRef[]>(() => [{ subject_type: 'user', subject_id: props.user.id }]);
const targetId = computed(() => transferTo.value[0]?.subject_id);
const deleteState = computed<DeleteState>(() => ({
  transferRequired: transferRequired.value,
  transferTo: targetId.value,
}));
const canSubmit = computed(() => !submitting.value && canSubmitDelete(deleteState.value));

async function submit(): Promise<void> {
  if (!canSubmit.value) {
    return;
  }
  submitting.value = true;
  error.value = '';
  try {
    await deleteUser(props.user.id, targetId.value);
    visible.value = false;
    ElMessage.success(t('users.toast.deleted'));
    emit('deleted');
  } catch (failure) {
    transferRequired.value = afterDeleteFailure(deleteState.value, failure).transferRequired;
    error.value = problemMessage(failure);
  } finally {
    submitting.value = false;
  }
}

function reset(): void {
  transferTo.value = [];
  transferRequired.value = false;
  error.value = '';
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('users.delete.title')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <p class="user-delete__warning">{{ t('users.delete.warning', { name: user.display_name }) }}</p>
    <ElForm label-position="top" @submit.prevent>
      <ElFormItem :label="t('users.delete.transferTo')" :required="transferRequired">
        <SubjectPicker
          v-model="transferTo"
          :types="USERS_ONLY"
          :exclude="exclude"
          :searcher="searchTransferTargets"
        />
      </ElFormItem>
    </ElForm>
    <ElAlert
      v-if="error"
      :type="transferRequired ? 'warning' : 'error'"
      :title="error"
      :closable="false"
      show-icon
    />
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="danger" :loading="submitting" :disabled="!canSubmit" @click="submit">
        {{ t('users.actions.delete') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.user-delete__warning {
  margin: 0 0 16px;
  line-height: 1.6;
  color: var(--el-color-danger);
}
</style>
