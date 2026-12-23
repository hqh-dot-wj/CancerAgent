<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { createFunctionTool } from '@/api/toolFunctions';
import type { ToolOut } from '@/api/tools';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { nameIssueText } from '@/components/iam/names';
import {
  newIdempotencyKey,
  TOOL_DESCRIPTION_MAX_LENGTH,
  TOOL_NAME_MAX_LENGTH,
} from '../list/toolForm';
import { toolProblemText } from '../problems';

/**
 * 新建函数工具（executor-v1.md 10.2、11.3）：填名称和说明，建出工具和带默认代码的草稿（还没发布，不能调用），
 * emit created 后由列表页跳到详情的「代码」页签。名称重复挂在名称下，其余错误写在表单底部。
 * Idempotency-Key 在打开时生成一次，失败后重试、重复点击都用同一个。
 */
defineOptions({ name: 'FunctionCreateDialog' });

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{ created: [tool: ToolOut] }>();

const NAME_DUPLICATE = 'TOOL_NAME_DUPLICATE';

const { t } = useI18n();
const form = reactive({ name: '', description: '' });
const errors = reactive({ name: '', description: '' });
const submitError = ref('');
const submitting = ref(false);
const ready = computed(() => form.name.trim() !== '');
let idempotencyKey = '';

watch(
  visible,
  (open) => {
    if (open) {
      idempotencyKey = newIdempotencyKey();
    }
  },
  { immediate: true },
);

function onError(error: unknown): void {
  if (problemCode(error) === NAME_DUPLICATE) {
    errors.name = toolProblemText(error);
  } else {
    submitError.value = toolProblemText(error);
  }
}

async function submit(): Promise<void> {
  Object.assign(errors, {
    name: nameIssueText(form.name),
    description: nameIssueText(form.description, { multiline: true }),
  });
  if (!ready.value || submitting.value || errors.name || errors.description) {
    return;
  }
  const description = form.description.trim();
  submitting.value = true;
  submitError.value = '';
  try {
    const tool = await createFunctionTool(
      { name: form.name.trim(), ...(description ? { description } : {}) },
      idempotencyKey,
    );
    ElMessage.success(t('tools.toast.created'));
    visible.value = false;
    emit('created', tool);
  } catch (error) {
    onError(error);
  } finally {
    submitting.value = false;
  }
}

function reset(): void {
  Object.assign(form, { name: '', description: '' });
  Object.assign(errors, { name: '', description: '' });
  submitError.value = '';
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('tools.function.createTitle')"
    width="520px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('tools.form.name')" :error="errors.name" required>
        <ElInput
          v-model="form.name"
          name="name"
          autocomplete="off"
          :maxlength="TOOL_NAME_MAX_LENGTH"
          @input="errors.name = ''"
        />
      </ElFormItem>
      <ElFormItem :label="t('tools.form.description')" :error="errors.description">
        <ElInput
          v-model="form.description"
          name="description"
          type="textarea"
          :rows="3"
          :maxlength="TOOL_DESCRIPTION_MAX_LENGTH"
          @input="errors.description = ''"
        />
      </ElFormItem>
      <ElAlert v-if="submitError" type="error" :title="submitError" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!ready" @click="submit">
        {{ t('tools.function.create') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
