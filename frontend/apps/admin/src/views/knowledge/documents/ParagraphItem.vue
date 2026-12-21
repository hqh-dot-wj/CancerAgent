<script setup lang="ts">
import { ElButton, ElSwitch, ElTag } from 'element-plus';
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ParagraphOut } from '@/api/knowledgeDocuments';
import ConfirmAction from '@/components/common/ConfirmAction.vue';

/**
 * 一个段落：标题路径、页码、正文（超过 6 行折叠）；
 * editable 时支持单段独立启停、在线编辑、关联问题治理与删除。
 */
const props = withDefaults(
  defineProps<{
    paragraph: Partial<ParagraphOut>;
    editable?: boolean;
  }>(),
  { editable: false },
);

const emit = defineEmits<{
  toggleEnabled: [enabled: boolean];
  edit: [];
  questions: [];
  remove: [];
}>();

const { t } = useI18n();
const body = ref<HTMLElement>();
const expanded = ref(false);
const overflowing = ref(false);
let observer: ResizeObserver | undefined;

const titlePath = computed(() => props.paragraph.title_path?.join(' / ') ?? '');
const questionCount = computed(() => props.paragraph.question_count ?? 0);
const paragraphEnabled = computed(() => props.paragraph.enabled ?? true);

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
  <article class="paragraph-item" :class="{ 'is-disabled': !paragraphEnabled }">
    <div v-if="titlePath || pages || editable || questionCount > 0" class="paragraph-item__bar">
      <div class="paragraph-item__meta">
        <span v-if="titlePath" class="paragraph-item__path">{{ titlePath }}</span>
        <span v-if="pages" class="paragraph-item__pages">{{ pages }}</span>
        <ElTag v-if="!editable && questionCount > 0" size="small" type="info">
          {{ t('kbDocuments.detail.questionCount', { n: questionCount }) }}
        </ElTag>
      </div>
      <div v-if="editable && paragraph.id" class="paragraph-item__actions">
        <ElSwitch
          :model-value="paragraphEnabled"
          size="small"
          :aria-label="t('kbDocuments.fields.enabled')"
          @update:model-value="emit('toggleEnabled', Boolean($event))"
        />
        <ElButton link type="primary" size="small" @click="emit('questions')">
          {{
            questionCount > 0
              ? t('kbDocuments.detail.questionCount', { n: questionCount })
              : t('kbDocuments.actions.questions')
          }}
        </ElButton>
        <ElButton link type="primary" size="small" @click="emit('edit')">
          {{ t('kbDocuments.actions.edit') }}
        </ElButton>
        <ConfirmAction
          :label="t('kbDocuments.actions.delete')"
          :message="t('kbDocuments.detail.paragraphDeleteConfirm')"
          type="danger"
          link
          @confirm="emit('remove')"
        />
      </div>
    </div>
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
$line-height: 22px;
$folded-lines: 6;

.paragraph-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: flex-start;
  padding: 4px 0;

  &.is-disabled {
    opacity: 0.6;
  }

  &__bar {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
    width: 100%;
  }

  &__meta {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }

  &__actions {
    display: inline-flex;
    gap: 10px;
    align-items: center;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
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
