<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage } from '@/api/problem';
import { claimNamespace } from '@/api/publishers';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { useDialogSubmit } from '@/composables/useDialogSubmit';
import { NAMESPACE_MAX_LENGTH } from '@/utils/limits';

/** 申领命名空间；仓库管理员是分配，直接生效，不用验证（docs/design/store-v1.md 4.3） */
const props = defineProps<{
  publisher: string;
  asAdmin: boolean;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [];
}>();

const { t } = useI18n();
const name = ref('');
const error = ref('');
const { submitting, run } = useDialogSubmit((failure) => {
  error.value = problemMessage(failure);
});

watch(visible, (open) => {
  if (open) {
    name.value = '';
    error.value = '';
  }
});

async function submit(): Promise<void> {
  const namespace = name.value.trim();
  if (!namespace) {
    return;
  }
  error.value = '';
  await run(async () => {
    await claimNamespace(props.publisher, namespace);
    ElMessage.success(t(props.asAdmin ? 'namespaces.assigned' : 'namespaces.claimed'));
    visible.value = false;
    emit('saved');
  });
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t(asAdmin ? 'namespaces.assign' : 'namespaces.claim')"
    width="480px"
    append-to-body
    destroy-on-close
    :close-on-click-modal="false"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('namespaces.name')" :error="error">
        <ElInput
          v-model="name"
          name="namespace"
          class="mono"
          placeholder="com.example"
          autocomplete="off"
          spellcheck="false"
          :maxlength="NAMESPACE_MAX_LENGTH"
          @input="error = ''"
        />
      </ElFormItem>
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton :disabled="submitting" @click="visible = false">
        {{ t('common.cancel') }}
      </ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!name.trim()" @click="submit">
        {{ t(asAdmin ? 'namespaces.assignAction' : 'namespaces.claimAction') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
