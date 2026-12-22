<script setup lang="ts">
import { ElTag } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { OperationAnnotationsOut, ToolhubWarning } from '@/api/tools';
import { annotationHints, suspiciousHits, truncatedLength } from './operationHints';

/**
 * 操作的小标签：「描述可疑」「描述已截断」，以及 annotations 的提示（只读、破坏性、幂等、访问外部）。
 * 悬停「描述可疑」看命中的片段，悬停「描述已截断」看原来的字符数。
 */
defineOptions({ name: 'OperationHints' });

const props = withDefaults(
  defineProps<{
    warnings?: readonly ToolhubWarning[];
    annotations?: OperationAnnotationsOut | null;
    /** 只标 warnings（annotations 另放在副作用开关旁边时） */
    warningsOnly?: boolean;
  }>(),
  { warnings: () => [], annotations: null, warningsOnly: false },
);

const { t } = useI18n();
const hits = computed(() => suspiciousHits(props.warnings));
const snippets = computed(() => hits.value.map((hit) => hit.snippet).join('\n'));
const truncated = computed(() => truncatedLength(props.warnings));
const hints = computed(() => (props.warningsOnly ? [] : annotationHints(props.annotations)));
</script>

<template>
  <span v-if="hits.length > 0 || truncated || hints.length > 0" class="operation-hints">
    <ElTag
      v-if="hits.length > 0"
      class="operation-hints__suspicious"
      type="danger"
      size="small"
      disable-transitions
      :title="snippets"
    >
      {{ t('tools.hints.suspicious') }}
    </ElTag>
    <ElTag
      v-if="truncated"
      type="info"
      size="small"
      disable-transitions
      :title="t('tools.hints.truncatedLength', { n: truncated })"
    >
      {{ t('tools.hints.truncated') }}
    </ElTag>
    <ElTag
      v-for="hint in hints"
      :key="hint"
      class="operation-hints__annotation"
      type="info"
      size="small"
      effect="plain"
      disable-transitions
    >
      {{ t(`tools.hints.${hint}`) }}
    </ElTag>
  </span>
</template>

<style scoped lang="scss">
.operation-hints {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: center;
}
</style>
