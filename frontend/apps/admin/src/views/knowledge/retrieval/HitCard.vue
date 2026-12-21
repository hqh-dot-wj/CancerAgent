<script setup lang="ts">
import { ElButton, ElCheckbox } from 'element-plus';
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { HitOut } from '@/api/knowledgeRetrieval';
import { hitScores, pageRange, titlePath } from './hitFormat';

/**
 * 一条命中：标题路径、文档名和页码、正文（超过 6 行折叠）、分数（没有的不显示）。
 * selectable 时左侧有勾选框；disabled 只挡住还没勾上的（到上限时）。
 */
const props = withDefaults(
  defineProps<{
    hit: HitOut;
    selectable?: boolean;
    checked?: boolean;
    disabled?: boolean;
  }>(),
  { selectable: false, checked: false, disabled: false },
);

const emit = defineEmits<{
  'update:checked': [checked: boolean];
}>();

const { t } = useI18n();
const contentRef = ref<HTMLElement>();
const expanded = ref(false);
const overflowing = ref(false);

const title = computed(() => titlePath(props.hit));
const scores = computed(() => hitScores(props.hit.scores));
const pages = computed(() => {
  const range = pageRange(props.hit);
  if (!range) {
    return '';
  }
  return range.end === null
    ? t('kbRetrieval.hit.page', { n: range.start })
    : t('kbRetrieval.hit.pages', { start: range.start, end: range.end });
});

/** 折叠状态下正文被截断了才给「展开」 */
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
      <p ref="contentRef" class="hit-card__content" :class="{ 'is-clamped': !expanded }">
        {{ hit.content }}
      </p>
      <ElButton v-if="overflowing" link type="primary" size="small" @click="expanded = !expanded">
        {{ expanded ? t('kbRetrieval.hit.collapse') : t('kbRetrieval.hit.expand') }}
      </ElButton>
      <div class="hit-card__scores">
        <span v-for="score in scores" :key="score.kind" class="hit-card__score">
          {{ t(`kbRetrieval.hit.scores.${score.kind}`) }} {{ score.value }}
        </span>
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

  &__scores {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }
}
</style>
