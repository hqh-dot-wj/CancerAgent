<script setup lang="ts">
import { ElButton, ElCheckbox, ElTag } from 'element-plus';
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { HitOut } from '@/api/knowledgeRetrieval';
import { hitScores, pageRange, titlePath } from './hitFormat';

/**
 * 一条命中：标题路径、文档名和页码、命中关联问法、上下邻段、正文（超过 6 行折叠）、分数、token 数与原地治理动作。
 */
const props = withDefaults(
  defineProps<{
    hit: HitOut;
    selectable?: boolean;
    editable?: boolean;
    checked?: boolean;
    disabled?: boolean;
  }>(),
  { selectable: false, editable: false, checked: false, disabled: false },
);

const emit = defineEmits<{
  'update:checked': [checked: boolean];
  bindQuestion: [hit: HitOut];
  editParagraph: [hit: HitOut];
}>();

const { t } = useI18n();
const contentRef = ref<HTMLElement>();
const expanded = ref(false);
const overflowing = ref(false);

const title = computed(() => titlePath(props.hit));
const scores = computed(() => hitScores(props.hit.scores));
const matchedQuestions = computed(() => props.hit.matched_questions ?? []);
const contextBefore = computed(() => props.hit.context_before ?? []);
const contextAfter = computed(() => props.hit.context_after ?? []);

const pages = computed(() => {
  const range = pageRange(props.hit);
  if (!range) {
    return '';
  }
  return range.end === null
    ? t('kbRetrieval.hit.page', { n: range.start })
    : t('kbRetrieval.hit.pages', { start: range.start, end: range.end });
});

async function measure(): Promise<void> {
  expanded.value = false;
  await nextTick();
  const element = contentRef.value;
  overflowing.value = element ? element.scrollHeight > element.clientHeight : false;
}

onMounted(measure);
watch(() => props.hit.content, measure);
</script>

<template>
  <article class="hit-card" :class="{ 'is-checked': checked }">
    <ElCheckbox
      v-if="selectable"
      class="hit-card__check"
      :model-value="checked"
      :disabled="disabled && !checked"
      :aria-label="t('kbRetrieval.hit.select')"
      @update:model-value="emit('update:checked', Boolean($event))"
    />
    <div class="hit-card__body">
      <header class="hit-card__head">
        <span v-if="title" class="hit-card__title">{{ title }}</span>
        <span class="hit-card__source">
          {{ hit.document_name }}<template v-if="pages"> · {{ pages }}</template>
        </span>
      </header>
      <div v-if="matchedQuestions.length > 0" class="hit-card__questions">
        <ElTag v-for="q in matchedQuestions" :key="q" size="small" type="success">
          {{ t('kbRetrieval.hit.matchedQuestion') }}: {{ q }}
        </ElTag>
      </div>
      <div v-if="contextBefore.length > 0" class="hit-card__neighbor">
        <span class="hit-card__neighbor-label">{{ t('kbRetrieval.hit.contextBefore') }}</span>
        <p v-for="(txt, idx) in contextBefore" :key="idx" class="hit-card__neighbor-text">
          {{ txt }}
        </p>
      </div>
      <p ref="contentRef" class="hit-card__content" :class="{ 'is-clamped': !expanded }">
        {{ hit.content }}
      </p>
      <ElButton v-if="overflowing" link type="primary" size="small" @click="expanded = !expanded">
        {{ expanded ? t('kbRetrieval.hit.collapse') : t('kbRetrieval.hit.expand') }}
      </ElButton>
      <div v-if="contextAfter.length > 0" class="hit-card__neighbor">
        <span class="hit-card__neighbor-label">{{ t('kbRetrieval.hit.contextAfter') }}</span>
        <p v-for="(txt, idx) in contextAfter" :key="idx" class="hit-card__neighbor-text">
          {{ txt }}
        </p>
      </div>
      <div class="hit-card__foot">
        <div class="hit-card__scores">
          <span v-for="score in scores" :key="score.kind" class="hit-card__score">
            {{ t(`kbRetrieval.hit.scores.${score.kind}`) }} {{ score.value }}
          </span>
          <span v-if="typeof hit.token_count === 'number'" class="hit-card__score">
            {{ t('kbRetrieval.hit.tokens', { n: hit.token_count }) }}
          </span>
        </div>
        <div v-if="editable" class="hit-card__actions">
          <ElButton link type="primary" size="small" @click="emit('bindQuestion', hit)">
            {{ t('kbRetrieval.hit.bindQuestion') }}
          </ElButton>
          <ElButton link type="primary" size="small" @click="emit('editParagraph', hit)">
            {{ t('kbRetrieval.hit.editParagraph') }}
          </ElButton>
        </div>
      </div>
    </div>
  </article>
</template>

<style scoped lang="scss">
.hit-card {
  display: flex;
  gap: 12px;
  align-items: flex-start;
  padding: 12px 16px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;

  &.is-checked {
    border-color: var(--el-color-primary-light-5);
  }

  &__check {
    height: 22px;
  }

  &__body {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 6px;
    align-items: flex-start;
    min-width: 0;
  }

  &__head {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
    align-items: baseline;
    font-size: 13px;
  }

  &__title {
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__source {
    color: var(--ap-text-secondary);
  }

  &__questions {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
  }

  &__neighbor {
    width: 100%;
    padding: 6px 10px;
    background-color: var(--el-fill-color-lighter);
    border-left: 2px solid var(--el-border-color);
    border-radius: 4px;
  }

  &__neighbor-label {
    font-size: 11px;
    color: var(--ap-text-secondary);
  }

  &__neighbor-text {
    margin: 2px 0 0;
    font-size: 12px;
    line-height: 1.5;
    color: var(--ap-text-secondary);
    white-space: pre-wrap;
  }

  &__content {
    margin: 0;
    font-size: 14px;
    line-height: 1.6;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
    white-space: pre-wrap;

    &.is-clamped {
      display: -webkit-box;
      overflow: hidden;
      -webkit-box-orient: vertical;
      -webkit-line-clamp: 6;
    }
  }

  &__foot {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
    width: 100%;
  }

  &__scores {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }

  &__actions {
    display: inline-flex;
    gap: 8px;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
