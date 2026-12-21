<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ParagraphOut } from '@/api/knowledgeDocuments';

/**
 * 一个段落：标题路径（用 / 连接）、页码、正文。正文超过 6 行时折叠，附「展开」「收起」。
 * 是否超过按渲染后的高度判断（容器宽度变了会重新判断），不按字数估。
 */
const props = defineProps<{
  paragraph: Partial<ParagraphOut>;
}>();

const { t } = useI18n();
const body = ref<HTMLElement>();
const expanded = ref(false);
const overflowing = ref(false);
let observer: ResizeObserver | undefined;

const titlePath = computed(() => props.paragraph.title_path?.join(' / ') ?? '');

const pages = computed(() => {
  const { page_start: start, page_end: end } = props.paragraph;
  if (typeof start !== 'number') {
    return '';
  }
  if (typeof end !== 'number' || end === start) {
    return t('kbDocuments.detail.page', { n: start });
  }
  return t('kbDocuments.detail.pageRange', { start, end });
});

function measure(): void {
  const element = body.value;
  if (element && !expanded.value) {
    overflowing.value = element.scrollHeight > element.clientHeight;
  }
}

onMounted(() => {
  measure();
  if (body.value && typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(measure);
    observer.observe(body.value);
  }
});

onBeforeUnmount(() => observer?.disconnect());
</script>

<template>
  <article class="paragraph-item">
    <div v-if="titlePath || pages" class="paragraph-item__meta">
      <span v-if="titlePath" class="paragraph-item__path">{{ titlePath }}</span>
      <span v-if="pages" class="paragraph-item__pages">{{ pages }}</span>
    </div>
    <!-- 正文按 pre-wrap 显示，用 v-text 免得模板缩进的空白混进去 -->
    <div
      ref="body"
      class="paragraph-item__content"
      :class="{ 'is-folded': !expanded }"
      v-text="paragraph.content"
    />
    <ElButton
      v-if="expanded || overflowing"
      class="paragraph-item__toggle"
      link
      type="primary"
      size="small"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      {{ expanded ? t('kbDocuments.detail.collapse') : t('kbDocuments.detail.expand') }}
    </ElButton>
  </article>
</template>

<style scoped lang="scss">
// 折叠高度 = 6 行 × 行高
$line-height: 22px;
$folded-lines: 6;

.paragraph-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: flex-start;
  padding: 4px 0;

  &__meta {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }

  &__path {
    color: var(--el-text-color-regular);
  }

  &__content {
    width: 100%;
    font-size: 13px;
    line-height: $line-height;
    color: var(--el-text-color-primary);
    overflow-wrap: anywhere;
    white-space: pre-wrap;

    &.is-folded {
      max-height: $line-height * $folded-lines;
      overflow: hidden;
    }
  }
}
</style>
