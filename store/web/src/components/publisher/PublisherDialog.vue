<script setup lang="ts">
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, reactive, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage } from '@/api/problem';
import { createPublisher } from '@/api/publishers';
import type { InvitationCreated } from '@/api/types';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { useDialogSubmit } from '@/composables/useDialogSubmit';
import { emailIssue } from '@/utils/email';
import { hasInvisible } from '@/utils/invisible';
import { EMAIL_MAX_LENGTH, NAME_MAX_LENGTH, PUBLISHER_NAME_PATTERN } from '@/utils/limits';

/** 新建发布者，同时生成第一个负责人的邀请链接（docs/design/store-v1.md 4.2） */
const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [invitation: InvitationCreated];
}>();

const { t } = useI18n();
const form = reactive({ name: '', displayName: '', email: '' });
const errors = reactive({ name: '', displayName: '', email: '', form: '' });
const { submitting, hasLeft, run } = useDialogSubmit((failure) => {
  errors.form = problemMessage(failure);
});
const ready = computed(() =>
  [form.name, form.displayName, form.email].every((value) => value.trim() !== ''),
);

watch(visible, (open) => {
  if (open) {
    Object.assign(form, { name: '', displayName: '', email: '' });
    Object.assign(errors, { name: '', displayName: '', email: '', form: '' });
  }
});

function check(): boolean {
  const issue = emailIssue(form.email.trim());
  errors.name = PUBLISHER_NAME_PATTERN.test(form.name.trim()) ? '' : t('publishers.nameInvalid');
  errors.displayName = hasInvisible(form.displayName.trim()) ? t('common.invisibleChar') : '';
  errors.email = issue ? t(issue) : '';
  errors.form = '';
  return errors.name === '' && errors.displayName === '' && errors.email === '';
}

async function submit(): Promise<void> {
  if (!ready.value || submitting.value || !check()) {
    return;
  }
  await run(async () => {
    const { invitation } = await createPublisher({
      name: form.name.trim(),
      display_name: form.displayName.trim(),
      owner_email: form.email.trim(),
    });
    if (hasLeft()) {
      // 链接只给这一次，没地方显示了
      ElMessage.warning(t('invitation.linkMissed', { email: invitation.email }));
      return;
    }
    visible.value = false;
    emit('created', invitation);
  });
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('publishers.create')"
    width="480px"
    append-to-body
    destroy-on-close
    :close-on-click-modal="false"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('publishers.columns.displayName')" :error="errors.displayName">
        <ElInput
          v-model="form.displayName"
          name="display_name"
          autocomplete="off"
          :maxlength="NAME_MAX_LENGTH"
          @input="errors.displayName = ''"
        />
      </ElFormItem>
      <ElFormItem :label="t('publishers.columns.name')" :error="errors.name">
        <ElInput
          v-model="form.name"
          name="name"
          class="mono"
          placeholder="example-team"
          autocomplete="off"
          spellcheck="false"
          :maxlength="NAME_MAX_LENGTH"
          @input="errors.name = ''"
        />
      </ElFormItem>
      <ElFormItem :label="t('publishers.ownerEmail')" :error="errors.email">
        <ElInput
          v-model="form.email"
          type="email"
          name="owner_email"
          autocomplete="off"
          :maxlength="EMAIL_MAX_LENGTH"
          @input="errors.email = ''"
        />
      </ElFormItem>
      <ElAlert v-if="errors.form" type="error" :title="errors.form" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton :disabled="submitting" @click="visible = false">
        {{ t('common.cancel') }}
      </ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!ready" @click="submit">
        {{ t('publishers.createAction') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
