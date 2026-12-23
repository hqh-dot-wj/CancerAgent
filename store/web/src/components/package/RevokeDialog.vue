<script setup lang="ts">
import {
  ElAlert,
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElMessage,
  ElRadio,
  ElRadioGroup,
} from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage } from '@/api/problem';
import type { RevokeInput, RevokeReason, RevokeResult } from '@/api/types';
import { useDialogSubmit } from '@/composables/useDialogSubmit';
import { useDraftStore } from '@/stores/drafts';
import { REVOKE_NOTE_MAX_LENGTH } from '@/utils/limits';

/**
 * 吊销一个版本、一个包的全部版本，或者一个发布者的全部包（store-v1.md 4.8）。
 * 要选原因、填说明，后果写在弹窗里；提交后等新的元数据发布出去才生效。选的、写的按对象记成草稿。
 */
const REASONS: readonly RevokeReason[] = ['malicious', 'vulnerability', 'policy', 'legal', 'other'];

const props = defineProps<{
  scope: 'version' | 'package' | 'publisher';
  /** 吊销的是哪一个，如 com.example/tool 1.2.0 */
  subject: string;
  submit: (input: RevokeInput) => Promise<RevokeResult>;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  revoked: [];
}>();

interface RevokeForm {
  reason: RevokeReason | undefined;
  note: string;
}

const blank = (): RevokeForm => ({ reason: undefined, note: '' });

const { t } = useI18n();
const drafts = useDraftStore();
const draftKey = computed(() => `revoke:${props.scope}:${props.subject}`);
const form = ref(blank());
const error = ref('');
const ready = computed(() => form.value.reason !== undefined && form.value.note.trim() !== '');
const { submitting, run } = useDialogSubmit((failure) => {
  error.value = problemMessage(failure);
});

watch(visible, (open) => {
  if (open) {
    form.value = drafts.open(draftKey.value, blank);
    error.value = '';
  }
});

/** 吊销了几个、驳回了几个。发布者一定停用了；整个包可能一个能动的都没有，不算失败 */
function showResult({ versions, rejected }: RevokeResult): void {
  if (props.scope === 'publisher') {
    ElMessage.success(t('revoke.publisherDone', { versions, rejected }));
  } else if (rejected > 0) {
    ElMessage.success(t('revoke.packageDone', { versions, rejected }));
  } else if (versions > 0) {
    ElMessage.success(t('revoke.done', { n: versions }));
  } else {
    ElMessage.info(t('revoke.none'));
  }
}

async function confirm(): Promise<void> {
  const { reason, note } = form.value;
  if (reason === undefined || !ready.value) {
    return;
  }
  error.value = '';
  await run(async () => {
    showResult(await props.submit({ reason, note: note.trim() }));
    drafts.drop(draftKey.value);
    visible.value = false;
    emit('revoked');
  });
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t(`revoke.title.${scope}`)"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
  >
    <p class="revoke__subject mono">{{ subject }}</p>
    <ElAlert
      class="revoke__warning"
      type="error"
      :title="t(`revoke.warning.${scope}`)"
      :closable="false"
      show-icon
    />
    <ElForm label-position="top" @submit.prevent="confirm">
      <ElFormItem :label="t('revoke.reasonLabel')" required>
        <ElRadioGroup v-model="form.reason" name="reason">
          <ElRadio v-for="reason in REASONS" :key="reason" :value="reason">
            {{ t(`revoke.reason.${reason}`) }}
          </ElRadio>
        </ElRadioGroup>
      </ElFormItem>
      <ElFormItem :label="t('revoke.note')" required>
        <ElInput
          v-model="form.note"
          type="textarea"
          name="note"
          :rows="3"
          :maxlength="REVOKE_NOTE_MAX_LENGTH"
          show-word-limit
        />
      </ElFormItem>
      <ElAlert v-if="error" type="error" :title="error" :closable="false" show-icon />
    </ElForm>
    <template #footer>
      <ElButton :disabled="submitting" @click="visible = false">
        {{ t('common.cancel') }}
      </ElButton>
      <ElButton type="danger" :loading="submitting" :disabled="!ready" @click="confirm">
        {{ t('revoke.action') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.revoke {
  &__subject {
    margin: 0 0 12px;
  }

  &__warning {
    margin-bottom: 16px;
  }
}
</style>
