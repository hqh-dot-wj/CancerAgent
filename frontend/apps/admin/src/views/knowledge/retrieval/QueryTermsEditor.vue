<script setup lang="ts">
import { ElButton, ElInput, ElMessage, ElTag } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { addTerms } from '@/api/knowledge';
import type { RetrievalTraceOut } from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import { MAX_TERM_CHARS } from '../limits';

/**
 * 召回一级的分词与同义词展开；有 edit 时点分词给它补同义词。
 * 后端把同义词并进已有术语，没有变化时返回空列表，这时提示「没有变化」而不是「已保存」，也不重跑。
 */
defineOptions({ name: 'QueryTermsEditor' });

const props = defineProps<{
  kbId: string;
  trace: Pick<RetrievalTraceOut, 'query_terms' | 'expanded_terms'>;
  editable: boolean;
}>();

const emit = defineEmits<{
  rerun: [];
}>();

const { t } = useI18n();
const pickedTerm = ref('');
const synonymInput = ref('');
const savingTerm = ref(false);

function pick(term: string): void {
  if (!props.editable) {
    return;
  }
  pickedTerm.value = term;
  synonymInput.value = '';
}

async function submitSynonym(): Promise<void> {
  const head = pickedTerm.value.trim();
  const syn = synonymInput.value.trim();
  if (!head || !syn || savingTerm.value) {
    return;
  }
  savingTerm.value = true;
  try {
    const changed = await addTerms(props.kbId, [`${head} = ${syn}`]);
    pickedTerm.value = '';
    synonymInput.value = '';
    if (changed.length === 0) {
      ElMessage.info(t('kbRetrieval.reverse.synonymUnchanged'));
      return;
    }
    ElMessage.success(t('kbBases.terms.savedSynonyms'));
    emit('rerun');
  } catch (error) {
    showProblem(error);
  } finally {
    savingTerm.value = false;
  }
}
</script>

<template>
  <div class="query-terms">
    <div class="query-terms__row">
      <span class="query-terms__label">{{ t('kbRetrieval.trace.terms') }}</span>
      <ElTag
        v-for="term in trace.query_terms"
        :key="term"
        size="small"
        :type="pickedTerm === term ? 'primary' : 'info'"
        class="query-terms__tag"
        :class="{ 'is-pickable': editable }"
        @click="pick(term)"
      >
        {{ term }}
        <template v-if="editable"> + {{ t('kbRetrieval.reverse.addSynonymFor') }}</template>
      </ElTag>
    </div>
    <div v-if="(trace.expanded_terms ?? []).length > 0" class="query-terms__row">
      <span class="query-terms__label">{{ t('kbRetrieval.trace.expandedTerms') }}</span>
      <ElTag v-for="term in trace.expanded_terms" :key="term" size="small" type="success">
        {{ term }}
      </ElTag>
    </div>
    <div v-if="editable && pickedTerm" class="query-terms__editor">
      <span class="query-terms__head">{{ pickedTerm }} =</span>
      <ElInput
        v-model="synonymInput"
        name="reverse_synonym"
        size="small"
        :maxlength="MAX_TERM_CHARS"
        :placeholder="t('kbBases.terms.fields.synonyms')"
        :aria-label="t('kbBases.terms.fields.synonyms')"
        @keydown.enter.prevent="submitSynonym"
      />
      <ElButton
        size="small"
        type="primary"
        :loading="savingTerm"
        :disabled="!synonymInput.trim()"
        @click="submitSynonym"
      >
        {{ t('kbBases.settings.save') }}
      </ElButton>
    </div>
  </div>
</template>

<style scoped lang="scss">
.query-terms {
  display: flex;
  flex-direction: column;
  gap: 8px;

  &__row {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }

  &__label {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__tag.is-pickable {
    cursor: pointer;
  }

  &__editor {
    display: flex;
    gap: 8px;
    align-items: center;
    max-width: 480px;
  }

  &__head {
    flex-shrink: 0;
    font-size: 13px;
    font-weight: 600;
  }
}
</style>
