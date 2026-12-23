<script setup lang="ts">
import {
  ElAlert,
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElMessage,
  ElRadioButton,
  ElRadioGroup,
} from 'element-plus';
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage } from '@/api/problem';
import { createInvitation } from '@/api/publishers';
import type { InvitationCreated, MemberRole } from '@/api/types';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { useDialogSubmit } from '@/composables/useDialogSubmit';
import { emailIssue } from '@/utils/email';
import { EMAIL_MAX_LENGTH } from '@/utils/limits';

/** 邀请成员：后端不发邮件，建好以后把链接交给对方。仓库管理员只能邀请负责人 */
const props = defineProps<{
  publisher: string;
  asAdmin: boolean;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [invitation: InvitationCreated];
}>();

const ROLES: readonly MemberRole[] = ['member', 'owner'];

const { t } = useI18n();
const form = reactive<{ email: string; role: MemberRole }>({ email: '', role: 'member' });
const emailError = ref('');
const error = ref('');
const { submitting, hasLeft, run } = useDialogSubmit((failure) => {
  error.value = problemMessage(failure);
});

watch(visible, (open) => {
  if (open) {
    Object.assign(form, { email: '', role: props.asAdmin ? 'owner' : 'member' });
    emailError.value = '';
    error.value = '';
  }
});

async function submit(): Promise<void> {
  const email = form.email.trim();
  if (!email) {
    return;
  }
  const issue = emailIssue(email);
  if (issue) {
    emailError.value = t(issue);
    return;
  }
  error.value = '';
  await run(async () => {
    const invitation = await createInvitation(props.publisher, { email, role: form.role });
    if (hasLeft()) {
      // 链接只给这一次，没地方显示了
      ElMessage.warning(t('invitation.linkMissed', { email }));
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
    :title="t(asAdmin ? 'members.inviteOwner' : 'members.invite')"
    width="480px"
    append-to-body
    destroy-on-close
    :close-on-click-modal="false"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('auth.email')" :error="emailError">
        <ElInput
          v-model="form.email"
          type="email"
          name="email"
          autocomplete="off"
          :maxlength="EMAIL_MAX_LENGTH"
          @input="emailError = ''"
        />
      </ElFormItem>
      <ElFormItem v-if="!asAdmin" :label="t('members.columns.role')">
        <ElRadioGroup v-model="form.role">
          <ElRadioButton v-for="role in ROLES" :key="role" :value="role">
            {{ t(`members.role.${role}`) }}
          </ElRadioButton>
        </ElRadioGroup>
      </ElFormItem>
      <ElAlert v-if="error" type="error" :title="error" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton :disabled="submitting" @click="visible = false">
        {{ t('common.cancel') }}
      </ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!form.email.trim()" @click="submit">
        {{ t('members.createLink') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
