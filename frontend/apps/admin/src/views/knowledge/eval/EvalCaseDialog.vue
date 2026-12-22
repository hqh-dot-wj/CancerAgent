<script setup lang="ts">
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElTag } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  createEvalCase,
  EVAL_CASE_PARAGRAPHS_MAX,
  type EvalCaseOut,
  type HitOut,
  QUERY_MAX_LENGTH,
  updateEvalCase,
} from '@/api/knowledgeRetrieval';
import { problemMessage } from '@/api/problem';
import {
  casePayload,
  type PickedParagraph,
  pickedFromCase,
  relabel,
  togglePicked,
} from './caseForm';
import ParagraphFinder from './ParagraphFinder.vue';

/**
 * 新建或编辑评测用例：问题 + 期望段落。期望段落从「找段落」的结果里勾选，已选的以标签列出、可移除，
 * 最多 EVAL_CASE_PARAGRAPHS_MAX 个；已失效的段落标成 warning。编辑时打开就用问题搜一次。
 */
const props = defineProps<{
  kbId: string;
  /** 要编辑的用例；不传时新建 */
  evalCase?: EvalCaseOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [evalCase: EvalCaseOut];
}>();

const QUESTION_MAX_ROWS = 4;
const QUESTION_ROWS = { minRows: 2, maxRows: QUESTION_MAX_ROWS };

const { t } = useI18n();
const question = ref('');
const picked = ref<PickedParagraph[]>([]);
const formError = ref('');
const saving = ref(false);

const editing = computed(() => props.evalCase !== undefined);
const pickedIds = computed(() => picked.value.map((item) => item.id));
const filled = computed(() => question.value.trim() !== '' && picked.value.length > 0);

watch(
  visible,
  (open) => {
    if (open) {
      question.value = props.evalCase?.question ?? '';
      picked.value = pickedFromCase(props.evalCase, t('kbRetrieval.cases.staleParagraph'));
      formError.value = '';
    }
  },
  { immediate: true },
);

function toggle(hit: HitOut, checked: boolean): void {
  picked.value = togglePicked(picked.value, hit, checked);
}

function remove(id: string): void {
  picked.value = picked.value.filter((item) => item.id !== id);
}

async function save(): Promise<void> {
  if (!filled.value || saving.value) {
    return;
  }
  saving.value = true;
  formError.value = '';
  const body = casePayload(question.value, picked.value);
  try {
    const saved = props.evalCase
      ? await updateEvalCase(props.kbId, props.evalCase.id, body)
      : await createEvalCase(props.kbId, body);
    visible.value = false;
    emit('saved', saved);
  } catch (error) {
    formError.value = problemMessage(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="editing ? t('kbRetrieval.cases.editTitle') : t('kbRetrieval.cases.create')"
    width="720px"
    append-to-body
    destroy-on-close
    :close-on-click-modal="false"
  >
    <ElForm label-position="top" @submit.prevent>
      <ElFormItem :label="t('kbRetrieval.cases.question')" required>
        <ElInput
          v-model="question"
          type="textarea"
          name="question"
          :autosize="QUESTION_ROWS"
          :maxlength="QUERY_MAX_LENGTH"
          show-word-limit
        />
      </ElFormItem>
      <ElFormItem :label="t('kbRetrieval.cases.paragraphs')" required>
        <div class="eval-case-dialog__picked">
          <ElTag
            v-for="item in picked"
            :key="item.id"
            :type="item.stale ? 'warning' : 'info'"
            :title="item.label"
            class="eval-case-dialog__tag"
            closable
            disable-transitions
            @close="remove(item.id)"
          >
            {{ item.label }}
          </ElTag>
          <span class="eval-case-dialog__count">
            {{ picked.length }} / {{ EVAL_CASE_PARAGRAPHS_MAX }}
          </span>
        </div>
      </ElFormItem>
    </ElForm>
    <ParagraphFinder
      :kb-id="kbId"
      :question="question"
      :selected="pickedIds"
      :limit="EVAL_CASE_PARAGRAPHS_MAX"
      :immediate="editing"
      @toggle="toggle"
      @results="picked = relabel(picked, $event)"
    />
    <ElAlert
      v-if="formError"
      class="eval-case-dialog__error"
      type="error"
      :title="formError"
      :closable="false"
      show-icon
    />
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="saving" :disabled="!filled" @click="save">
        {{ t('kbRetrieval.cases.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.eval-case-dialog {
  &__picked {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
    width: 100%;
  }

  &__tag {
    max-width: 280px;

    :deep(.el-tag__content) {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
  }

  &__count {
    margin-left: auto;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }

  &__error {
    margin-top: 12px;
  }
}
</style>
