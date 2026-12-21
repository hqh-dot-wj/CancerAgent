<script setup lang="ts">
import { ProblemDetailError } from '@agent-platform/api-client';
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type TermOut, updateTermSynonyms } from '@/api/knowledge';
import { problemMessage } from '@/api/problem';
import { splitSynonyms, TERM_SYNONYMS_MAX } from './terms';

const TERM_INVALID = 'TERM_INVALID';
const INPUT_ROWS = 5;

defineOptions({ name: 'TermSynonymsDialog' });

const props = defineProps<{
  kbId: string;
  term: TermOut | null;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [term: TermOut];
}>();

const { t } = useI18n();
const text = ref('');
const failure = ref('');
const submitting = ref(false);

const synonyms = computed(() => splitSynonyms(text.value));
const tooMany = computed(() => synonyms.value.length > TERM_SYNONYMS_MAX);
const fieldError = computed(() =>
  tooMany.value ? t('kbBases.terms.tooMany', { max: TERM_SYNONYMS_MAX }) : failure.value,
);

watch(
  () => [visible.value, props.term] as const,
  ([open, current]) => {
    if (open && current) {
      text.value = (current.synonyms ?? []).join('\n');
      failure.value = '';
    }
  },
  { immediate: true },
);

function failureText(error: unknown): string {
  if (error instanceof ProblemDetailError && error.problem.code === TERM_INVALID) {
    return error.problem.detail || problemMessage(error);
  }
  return problemMessage(error);
}

async function submit(): Promise<void> {
  if (!props.term || tooMany.value || submitting.value) {
    return;
  }
  submitting.value = true;
  failure.value = '';
  try {
    const updated = await updateTermSynonyms(props.kbId, props.term.id, synonyms.value);
    ElMessage.success(t('kbBases.terms.savedSynonyms'));
    visible.value = false;
    emit('saved', updated);
  } catch (error) {
    failure.value = failureText(error);
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="
      term ? `${term.term} · ${t('kbBases.terms.editSynonyms')}` : t('kbBases.terms.editSynonyms')
    "
    width="460px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('kbBases.terms.fields.synonyms')" :error="fieldError">
        <ElInput
          v-model="text"
          name="synonyms"
          type="textarea"
          :rows="INPUT_ROWS"
          :placeholder="t('kbBases.terms.synonymsPlaceholder')"
          @input="failure = ''"
        />
      </ElFormItem>
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="tooMany" @click="submit">
        {{ t('kbBases.settings.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
