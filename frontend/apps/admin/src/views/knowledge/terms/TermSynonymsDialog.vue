<script setup lang="ts">
import { ProblemDetailError } from '@agent-platform/api-client';
import { ElButton, ElDialog, ElForm, ElFormItem, ElMessage } from 'element-plus';
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type TermOut, updateTermSynonyms } from '@/api/knowledge';
import { problemMessage } from '@/api/problem';
import { MAX_TERM_CHARS } from '../limits';
import TagListInput from '@/components/common/TagListInput.vue';
import { TERM_SYNONYMS_MAX } from './terms';

const TERM_INVALID = 'TERM_INVALID';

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
const synonyms = ref<string[]>([]);
const failure = ref('');
const submitting = ref(false);

watch(
  () => [visible.value, props.term] as const,
  ([open, current]) => {
    if (open && current) {
      synonyms.value = [...(current.synonyms ?? [])];
      failure.value = '';
    }
  },
  { immediate: true },
);

watch(synonyms, () => {
  failure.value = '';
});

function failureText(error: unknown): string {
  if (error instanceof ProblemDetailError && error.problem.code === TERM_INVALID) {
    return error.problem.detail || problemMessage(error);
  }
  return problemMessage(error);
}

async function submit(): Promise<void> {
  if (!props.term || submitting.value) {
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
      <ElFormItem :label="t('kbBases.terms.fields.synonyms')" :error="failure">
        <TagListInput
          v-model="synonyms"
          name="synonyms"
          :max="TERM_SYNONYMS_MAX"
          :max-length="MAX_TERM_CHARS"
          :placeholder="t('kbBases.terms.fields.synonyms')"
        />
      </ElFormItem>
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" @click="submit">
        {{ t('kbBases.settings.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
