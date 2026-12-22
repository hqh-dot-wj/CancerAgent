<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElButton } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { foldedText } from './diffText';

/**
 * 版本对比里一侧的值：没有值时写占位符；超过 FOLD_LENGTH 个字符时折叠，可以展开、收起。
 * 旧的一侧淡红底，新的一侧淡绿底。
 */
defineOptions({ name: 'DiffValue' });

const props = defineProps<{
  /** diffText.ts 的 valueText：null 是没有值 */
  text: string | null;
  side: 'before' | 'after';
}>();

const { t } = useI18n();
const expanded = ref(false);
const folded = computed(() => (props.text === null ? null : foldedText(props.text)));
const shown = computed(() => {
  if (props.text === null) {
    return EMPTY_VALUE;
  }
  return folded.value !== null && !expanded.value ? folded.value : props.text;
});
</script>

<template>
  <div :class="['diff-value', `diff-value--${side}`, { 'diff-value--empty': text === null }]">
    <pre class="diff-value__text">{{ shown }}</pre>
    <ElButton
      v-if="folded !== null"
      class="diff-value__toggle"
      link
      type="primary"
      size="small"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      {{ expanded ? t('agentVersions.diff.collapse') : t('agentVersions.diff.expand') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.diff-value {
  display: flex;
  flex-direction: column;
  gap: 2px;
  align-items: flex-start;
  min-width: 0;
  padding: 4px 8px;
  border-radius: 4px;

  &--before {
    background: var(--el-color-danger-light-9);
  }

  &--after {
    background: var(--el-color-success-light-9);
  }

  &--empty {
    color: var(--ap-text-secondary);
    background: none;
  }

  &__text {
    width: 100%;
    margin: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    line-height: 1.6;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }
}
</style>
