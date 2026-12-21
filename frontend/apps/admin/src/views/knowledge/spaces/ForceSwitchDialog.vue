<script setup lang="ts">
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  FORCE_REASON_MAX_LENGTH,
  FORCE_REASON_MIN_LENGTH,
  type MigrationOut,
  switchMigration,
} from '@/api/knowledgeSpaces';
import { problemMessage } from '@/api/problem';
import { nameIssueText } from '@/components/iam/names';
import { useModelCatalog } from '@/components/model';
import MigrationEval from './MigrationEval.vue';

/**
 * 评测不达标时强制切换：列出新旧指标，填理由（长度交给输入框的 minlength、maxlength）。
 * 理由的规则同后端 TEXT_RULE：去首尾空白后计字数，可以换行，不能有不可见字符。
 * 提交成功、失败都 emit acted，由列表重新加载（缺向量时后端会把迁移退回回填）。
 */
const props = defineProps<{
  kbId: string;
  migration: MigrationOut | undefined;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  acted: [];
}>();

const { t } = useI18n();
const catalog = useModelCatalog();
const reason = ref('');
const reasonError = ref('');
const formError = ref('');
const submitting = ref(false);

const filled = computed(() => [...reason.value.trim()].length >= FORCE_REASON_MIN_LENGTH);
const toName = computed(() => catalog.spaceLabel(props.migration?.to_space_id));

watch(visible, (open) => {
  if (open) {
    reason.value = '';
    reasonError.value = '';
    formError.value = '';
  }
});

async function submit(): Promise<void> {
  const migration = props.migration;
  if (!migration || !filled.value || submitting.value) {
    return;
  }
  reasonError.value = nameIssueText(reason.value, { multiline: true });
  if (reasonError.value) {
    return;
  }
  submitting.value = true;
  formError.value = '';
  try {
    await switchMigration(props.kbId, migration.id, reason.value.trim());
    visible.value = false;
    ElMessage.success(t('kbSpaces.toast.switched'));
  } catch (error) {
    formError.value = problemMessage(error);
  } finally {
    submitting.value = false;
    emit('acted');
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('kbSpaces.force.title')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
  >
    <p class="force-switch__message">{{ t('kbSpaces.confirm.switch', { name: toName }) }}</p>
    <MigrationEval v-if="migration" class="force-switch__metrics" :migration="migration" />
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('kbSpaces.force.reason')" :error="reasonError" required>
        <ElInput
          v-model="reason"
          type="textarea"
          name="force_reason"
          :rows="3"
          :minlength="FORCE_REASON_MIN_LENGTH"
          :maxlength="FORCE_REASON_MAX_LENGTH"
          show-word-limit
          @input="reasonError = ''"
        />
      </ElFormItem>
      <ElAlert v-if="formError" type="error" :title="formError" :closable="false" show-icon />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="danger" :loading="submitting" :disabled="!filled" @click="submit">
        {{ t('kbSpaces.force.title') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.force-switch {
  &__message {
    margin: 0 0 12px;
    line-height: 1.6;
  }

  &__metrics {
    margin-bottom: 16px;
  }
}
</style>
