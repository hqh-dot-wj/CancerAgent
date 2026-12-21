<script setup lang="ts">
import { ProblemDetailError } from '@agent-platform/api-client';
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { addTerms, type TermOut } from '@/api/knowledge';
import { problemMessage } from '@/api/problem';
import { splitTerms, TERMS_PER_REQUEST_MAX } from './terms';

const TERM_INVALID = 'TERM_INVALID';
const INPUT_ROWS = 8;

/**
 * 添加术语：多行输入，一行一个或用逗号、顿号分隔；去重、去空后提交，一次最多 200 个。
 * 提交按钮上显示要添加的个数；成功后提示实际新增几个（已有的被跳过）。
 */
defineOptions({ name: 'TermAddDialog' });

const props = defineProps<{
  kbId: string;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  added: [terms: TermOut[]];
}>();

const { t } = useI18n();
const text = ref('');
const failure = ref('');
const submitting = ref(false);

const terms = computed(() => splitTerms(text.value));
const tooMany = computed(() => terms.value.length > TERMS_PER_REQUEST_MAX);
const fieldError = computed(() =>
  tooMany.value ? t('kbBases.terms.tooMany', { max: TERMS_PER_REQUEST_MAX }) : failure.value,
);
const submitText = computed(() =>
  terms.value.length > 0
    ? t('kbBases.terms.submitCount', { n: terms.value.length })
    : t('kbBases.terms.submit'),
);
const submittable = computed(() => terms.value.length > 0 && !tooMany.value);

/** TERM_INVALID 的 detail 指出是哪一个、为什么（「xx」：术语不能超过 64 个字符），直接显示它 */
function failureText(error: unknown): string {
  if (error instanceof ProblemDetailError && error.problem.code === TERM_INVALID) {
    return error.problem.detail || problemMessage(error);
  }
  return problemMessage(error);
}

function addedText(added: number, submitted: number): string {
  const skipped = submitted - added;
  return skipped > 0
    ? t('kbBases.terms.addedSkipped', { n: added, skipped })
    : t('kbBases.terms.added', { n: added });
}

async function submit(): Promise<void> {
  if (!submittable.value || submitting.value) {
    return;
  }
  const batch = terms.value;
  submitting.value = true;
  failure.value = '';
  try {
    const added = await addTerms(props.kbId, batch);
    ElMessage.success(addedText(added.length, batch.length));
    visible.value = false;
    emit('added', added);
  } catch (error) {
    failure.value = failureText(error);
  } finally {
    submitting.value = false;
  }
}

function reset(): void {
  text.value = '';
  failure.value = '';
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('kbBases.terms.add')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('kbBases.terms.input')" :error="fieldError" required>
        <ElInput
          v-model="text"
          name="terms"
          type="textarea"
          :rows="INPUT_ROWS"
          :placeholder="t('kbBases.terms.placeholder')"
          @input="failure = ''"
        />
      </ElFormItem>
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!submittable" @click="submit">
        {{ submitText }}
      </ElButton>
    </template>
  </ElDialog>
</template>
