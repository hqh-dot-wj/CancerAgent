<script setup lang="ts">
import {
  ElButton,
  ElCheckbox,
  ElDialog,
  ElInput,
  ElInputNumber,
  ElMessage,
  vLoading,
} from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  batchCreateEvalCases,
  type EvalCaseIn,
  QUERY_MAX_LENGTH,
  synthesizeEvalCases,
} from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import ModelTargetSelect from '@/components/model/ModelTargetSelect.vue';

interface DraftCase {
  id: number;
  checked: boolean;
  question: string;
  paragraphId: string;
  documentName: string;
  preview: string;
}

const DEFAULT_COUNT = 10;
const MAX_COUNT = 30;

defineOptions({ name: 'EvalSynthesizeDialog' });

const props = defineProps<{
  kbId: string;
  remainingQuota: number;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [];
}>();

const { t } = useI18n();
const modelOrRoute = ref<string | null>(null);
const sampleCount = ref(DEFAULT_COUNT);
const generating = ref(false);
const saving = ref(false);
const drafts = ref<DraftCase[]>([]);

const maxAllowed = computed(() => Math.max(1, Math.min(MAX_COUNT, props.remainingQuota)));

const selectedCases = computed<EvalCaseIn[]>(() =>
  drafts.value
    .filter((item) => item.checked && item.question.trim() !== '')
    .slice(0, props.remainingQuota)
    .map((item) => ({
      question: item.question.trim(),
      expected_paragraph_ids: [item.paragraphId],
    })),
);

function reset(): void {
  drafts.value = [];
  sampleCount.value = Math.min(DEFAULT_COUNT, maxAllowed.value);
}

async function generate(): Promise<void> {
  if (!modelOrRoute.value || generating.value) {
    return;
  }
  generating.value = true;
  try {
    const res = await synthesizeEvalCases(props.kbId, {
      count: Math.min(sampleCount.value, maxAllowed.value),
      model_or_route: modelOrRoute.value,
    });
    drafts.value = res.candidates.map((cand, index) => ({
      id: index + 1,
      checked: true,
      question: cand.question,
      paragraphId: cand.expected_paragraph_id,
      documentName: cand.document_name,
      preview: cand.snippet,
    }));
  } catch (error) {
    showProblem(error);
  } finally {
    generating.value = false;
  }
}

async function saveSelected(): Promise<void> {
  const payload = selectedCases.value;
  if (payload.length === 0 || saving.value) {
    return;
  }
  saving.value = true;
  try {
    const created = await batchCreateEvalCases(props.kbId, payload);
    ElMessage.success(t('kbRetrieval.cases.synthesizedSaved', { n: created.length }));
    visible.value = false;
    emit('saved');
  } catch (error) {
    showProblem(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('kbRetrieval.cases.synthesizeTitle')"
    width="720px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <div v-loading="generating" class="eval-synth">
      <div class="eval-synth__controls">
        <ModelTargetSelect
          v-model="modelOrRoute"
          category="llm"
          :placeholder="t('kbRetrieval.cases.synthesizeModel')"
          :aria-label="t('kbRetrieval.cases.synthesizeModel')"
        />
        <ElInputNumber
          v-model="sampleCount"
          name="synthesize_count"
          :min="1"
          :max="maxAllowed"
          :step="1"
          :precision="0"
          :aria-label="t('kbRetrieval.cases.synthesizeCount')"
          controls-position="right"
        />
        <ElButton
          type="primary"
          plain
          :disabled="!modelOrRoute"
          :loading="generating"
          @click="generate"
        >
          {{ t('kbRetrieval.cases.synthesizeStart') }}
        </ElButton>
      </div>

      <ul v-if="drafts.length > 0" class="eval-synth__list">
        <li v-for="item in drafts" :key="item.id" class="eval-synth__item">
          <ElCheckbox v-model="item.checked" />
          <div class="eval-synth__body">
            <ElInput v-model="item.question" size="small" :maxlength="QUERY_MAX_LENGTH" />
            <p class="eval-synth__meta">
              <strong>{{ item.documentName }}</strong> · {{ item.preview }}
            </p>
          </div>
        </li>
      </ul>
    </div>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton
        type="primary"
        :loading="saving"
        :disabled="selectedCases.length === 0"
        @click="saveSelected"
      >
        {{ t('kbRetrieval.cases.synthesizeSave', { n: selectedCases.length }) }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.eval-synth {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 80px;

  &__controls {
    display: flex;
    gap: 10px;
    align-items: center;

    :deep(.el-select) {
      flex: 1;
    }
  }

  &__list {
    display: flex;
    flex-direction: column;
    gap: 8px;
    max-height: 360px;
    padding: 0;
    margin: 0;
    overflow-y: auto;
    list-style: none;
  }

  &__item {
    display: flex;
    gap: 10px;
    align-items: flex-start;
    padding: 10px;
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 6px;
  }

  &__body {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 6px;
    min-width: 0;
  }

  &__meta {
    margin: 0;
    font-size: 12px;
    line-height: 1.5;
    color: var(--ap-text-secondary);
  }
}
</style>
