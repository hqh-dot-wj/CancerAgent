<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { OperationDefinitionOut, ToolhubWarning } from '@/api/tools';
import OperationHints from '../OperationHints.vue';
import { suspiciousHits } from '../operationHints';

/**
 * 操作定义的全文：标题、描述（命中可疑模式时列出片段）、输入结构、输出结构、标注。
 * 结构按服务给的原样缩进显示，不排序。
 */
defineOptions({ name: 'OperationDefinition' });

const props = withDefaults(
  defineProps<{
    definition: OperationDefinitionOut;
    warnings?: readonly ToolhubWarning[];
  }>(),
  { warnings: () => [] },
);

const { t } = useI18n();
const hits = computed(() => suspiciousHits(props.warnings));

function json(value: unknown): string {
  return JSON.stringify(value, null, 2);
}
</script>

<template>
  <dl class="operation-definition">
    <dt>{{ t('tools.operations.sections.title') }}</dt>
    <dd>{{ definition.title || EMPTY_VALUE }}</dd>
    <dt>{{ t('tools.operations.sections.description') }}</dt>
    <dd>
      <p class="operation-definition__description">
        {{ definition.description || EMPTY_VALUE }}
      </p>
      <OperationHints :warnings="warnings" warnings-only />
      <ul v-if="hits.length > 0" class="operation-definition__hits">
        <li v-for="(hit, index) in hits" :key="index">
          <code>{{ hit.field }}</code>
          <span>{{ hit.snippet }}</span>
        </li>
      </ul>
    </dd>
    <dt>{{ t('tools.operations.sections.input_schema') }}</dt>
    <dd>
      <pre class="operation-definition__json">{{ json(definition.input_schema) }}</pre>
    </dd>
    <dt>{{ t('tools.operations.sections.output_schema') }}</dt>
    <dd>
      <pre v-if="definition.output_schema" class="operation-definition__json">{{
        json(definition.output_schema)
      }}</pre>
      <template v-else>{{ EMPTY_VALUE }}</template>
    </dd>
    <template v-if="definition.annotations">
      <dt>{{ t('tools.operations.sections.annotations') }}</dt>
      <dd>
        <OperationHints :annotations="definition.annotations" />
        <pre class="operation-definition__json">{{ json(definition.annotations) }}</pre>
      </dd>
    </template>
  </dl>
</template>

<style scoped lang="scss">
.operation-definition {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 12px 16px;
  margin: 0;

  dt {
    font-size: 13px;
    line-height: 22px;
    color: var(--ap-text-secondary);
  }

  dd {
    display: flex;
    flex-direction: column;
    gap: 6px;
    align-items: flex-start;
    min-width: 0;
    margin: 0;
    font-size: 14px;
    line-height: 22px;
  }

  &__description {
    margin: 0;
    white-space: pre-wrap;
  }

  &__hits {
    padding-left: 16px;
    margin: 0;
    font-size: 13px;
    color: var(--el-color-danger);

    code {
      margin-right: 6px;
    }
  }

  &__json {
    width: 100%;
    max-height: 320px;
    padding: 8px;
    margin: 0;
    overflow: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    line-height: 1.6;
    background: var(--el-fill-color-lighter);
    border-radius: 4px;
  }
}
</style>
