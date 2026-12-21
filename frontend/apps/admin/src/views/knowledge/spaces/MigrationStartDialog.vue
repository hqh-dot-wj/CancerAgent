<script setup lang="ts">
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElMessage, ElSwitch } from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { type MigrationOut, startMigration } from '@/api/knowledgeSpaces';
import { problemMessage } from '@/api/problem';
import { confirmThenRun } from '@/components/common/confirm';
import { SpaceSelect } from '@/components/model';

/**
 * 发起换向量模型：选目标空间（排除当前空间）、是否校验通过后自动切换；
 * 提交前确认会产生的模型调用费用。失败（已有未结束的迁移、空间不存在等）显示在弹窗里。
 */
const props = defineProps<{
  kb: KnowledgeBaseOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  started: [migration: MigrationOut];
}>();

function emptyForm() {
  return { spaceId: null as number | null, autoSwitch: false };
}

const { t } = useI18n();
const form = reactive(emptyForm());
const formError = ref('');
const submitting = ref(false);

const exclude = computed(() => [props.kb.space_id]);
const filled = computed(() => form.spaceId !== null);

watch(visible, (open) => {
  if (open) {
    Object.assign(form, emptyForm());
    formError.value = '';
  }
});

async function start(spaceId: number): Promise<void> {
  const migration = await startMigration(props.kb.id, {
    target_space_id: spaceId,
    auto_switch: form.autoSwitch,
  });
  visible.value = false;
  ElMessage.success(t('kbSpaces.toast.started'));
  emit('started', migration);
}

async function submit(): Promise<void> {
  const spaceId = form.spaceId;
  if (spaceId === null || submitting.value) {
    return;
  }
  submitting.value = true;
  formError.value = '';
  const options = {
    title: t('kbSpaces.start'),
    message: t('kbSpaces.startDialog.confirm'),
    confirmText: t('kbSpaces.startDialog.submit'),
  };
  await confirmThenRun(
    options,
    () => start(spaceId),
    (error) => {
      formError.value = problemMessage(error);
    },
  );
  submitting.value = false;
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('kbSpaces.start')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('kbSpaces.startDialog.target')" required>
        <SpaceSelect
          v-model="form.spaceId"
          :exclude="exclude"
          :aria-label="t('kbSpaces.startDialog.target')"
        />
      </ElFormItem>
      <ElFormItem>
        <ElSwitch
          v-model="form.autoSwitch"
          name="auto_switch"
          :active-text="t('kbSpaces.startDialog.autoSwitch')"
        />
      </ElFormItem>
      <ElAlert v-if="formError" type="error" :title="formError" :closable="false" show-icon />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!filled" @click="submit">
        {{ t('kbSpaces.startDialog.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
