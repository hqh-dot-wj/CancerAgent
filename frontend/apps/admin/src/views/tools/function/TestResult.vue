<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { FunctionTestOut, StreamTextOut } from '@/api/toolFunctions';
import StatusTag from '@/components/common/StatusTag.vue';
import { useRunText } from '@/views/agents/debug/runText';
import { issueText } from './functionForm';
import { outputText, TEST_STATUS_TONES } from './testRun';

/**
 * 试运行的结果（executor-v1.md 10.6）：状态和耗时，错误（executor 的错误码的文案接上后端的消息），输出，
 * 按 output_schema 校验出的问题，stdout、stderr（脱敏、截断过的标「已截断」），traceback。空的部分不显示。
 */
defineOptions({ name: 'FunctionTestResult' });

const props = defineProps<{
  result: FunctionTestOut;
}>();

interface StreamBlock {
  key: 'stdout' | 'stderr';
  stream: StreamTextOut;
}

const { t, te } = useI18n();
const text = useRunText();

const errorText = computed(() => {
  const { error_code: code, error_message: message } = props.result;
  const key = `tools.function.test.errorCodes.${code ?? ''}`;
  const label = code && te(key) ? t(key) : (code ?? '');
  if (label && message) {
    return t('tools.problemWithDetail', { message: label, detail: message });
  }
  return label || message || '';
});
const output = computed(() => outputText(props.result.output));
const streams = computed<StreamBlock[]>(() =>
  (['stdout', 'stderr'] as const)
    .map((key) => ({ key, stream: props.result[key] }))
    .filter((block) => block.stream.text !== ''),
);
</script>

<template>
  <div class="test-result">
    <div class="test-result__status">
      <StatusTag
        :tone="TEST_STATUS_TONES[result.status]"
        :label="t(`tools.function.test.status.${result.status}`)"
      />
      <span class="test-result__elapsed">{{ text.duration(result.elapsed_ms) }}</span>
    </div>
    <dl class="test-result__blocks">
      <div v-if="errorText" class="test-result__block">
        <dt class="test-result__label">{{ t('tools.function.test.error') }}</dt>
        <dd class="test-result__value test-result__error">{{ errorText }}</dd>
      </div>
      <div v-if="output" class="test-result__block">
        <dt class="test-result__label">{{ t('tools.function.test.output') }}</dt>
        <dd class="test-result__value">
          <pre class="test-result__pre">{{ output }}</pre>
        </dd>
      </div>
      <div v-if="result.output_issues.length > 0" class="test-result__block">
        <dt class="test-result__label">{{ t('tools.function.test.outputIssues') }}</dt>
        <dd class="test-result__value">
          <ul class="test-result__issues">
            <li v-for="(issue, index) in result.output_issues" :key="index">
              {{ issueText({ pointer: issue.path, message: issue.message }) }}
            </li>
          </ul>
        </dd>
      </div>
      <div v-for="block in streams" :key="block.key" class="test-result__block">
        <dt class="test-result__label">
          {{ t(`tools.function.test.${block.key}`) }}
          <StatusTag
            v-if="block.stream.truncated"
            tone="warning"
            :label="t('tools.function.test.truncated')"
          />
        </dt>
        <dd class="test-result__value">
          <pre class="test-result__pre">{{ block.stream.text }}</pre>
        </dd>
      </div>
      <div v-if="result.traceback" class="test-result__block">
        <dt class="test-result__label">{{ t('tools.function.test.traceback') }}</dt>
        <dd class="test-result__value">
          <pre class="test-result__pre">{{ result.traceback }}</pre>
        </dd>
      </div>
    </dl>
  </div>
</template>

<style scoped lang="scss">
.test-result {
  display: grid;
  gap: 12px;

  &__blocks {
    display: grid;
    gap: 12px;
    margin: 0;
  }

  &__status {
    display: flex;
    gap: 8px;
    align-items: center;
  }

  &__elapsed {
    font-size: 13px;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }

  &__block {
    display: grid;
    gap: 4px;
  }

  &__label {
    display: flex;
    gap: 6px;
    align-items: center;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__value {
    min-width: 0;
    margin: 0;
  }

  &__error {
    font-size: 13px;
    color: var(--el-color-danger);
    overflow-wrap: anywhere;
  }

  &__issues {
    padding-left: 18px;
    margin: 0;
    font-size: 12px;
    line-height: 1.6;
    color: var(--el-color-danger);
  }

  &__pre {
    max-height: 320px;
    padding: 6px 8px;
    margin: 0;
    overflow: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    background: var(--ap-bg-page);
    border-radius: 4px;
  }
}
</style>
