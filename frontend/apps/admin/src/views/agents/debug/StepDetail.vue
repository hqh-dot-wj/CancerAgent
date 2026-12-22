<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { getRunStep, type RunStepDetailOut, type RunStepOut } from '@/api/agentRuns';
import { showProblem } from '@/api/problem';
import StatusTag from '@/components/common/StatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { formatValue, hasValue } from './runFormat';
import { useRunText } from './runText';

/**
 * 步骤展开后（admin-agent-v1.md 第 5.5 节）：输入、输出的预览（格式化的 JSON）和错误；
 * 「完整内容」按 GET /runs/{id}/steps/{step_id} 取完整值，超过 64 KiB 截断的标「已截断」。
 */
const props = defineProps<{
  runId: string;
  step: RunStepOut;
}>();

const { t } = useI18n();
const text = useRunText();
const full = shallowRef<RunStepDetailOut | null>(null);
const load = useLatestLoad({ onError: showProblem });

const blocks = computed(() => {
  const detail = full.value;
  return [
    {
      key: 'input',
      label: t('agentRuns.steps.input'),
      value: detail ? detail.input : props.step.input_preview,
      truncated: detail?.input_truncated === true,
    },
    {
      key: 'output',
      label: t('agentRuns.steps.output'),
      value: detail ? detail.output : props.step.output_preview,
      truncated: detail?.output_truncated === true,
    },
  ].filter((block) => hasValue(block.value));
});

// 错误码的文案后面接上后端的 message（模型、工具给的原因）
const errorText = computed(() => {
  const error = props.step.error;
  if (!error) {
    return '';
  }
  const codeText = text.errorText(error);
  return error.message && error.message !== codeText
    ? t('agentRuns.steps.errorWithMessage', { text: codeText, message: error.message })
    : codeText;
});

function showFull(): void {
  void load.run(
    (signal) => getRunStep(props.runId, props.step.id, signal),
    (detail) => {
      full.value = detail;
    },
  );
}
</script>

<template>
  <div class="step-detail">
    <dl class="step-detail__blocks">
      <div v-for="block in blocks" :key="block.key" class="step-detail__block">
        <dt class="step-detail__label">
          {{ block.label }}
          <StatusTag
            v-if="block.truncated"
            tone="warning"
            :label="t('agentRuns.steps.truncated')"
          />
        </dt>
        <dd class="step-detail__value">
          <pre class="step-detail__pre">{{ formatValue(block.value) }}</pre>
        </dd>
      </div>
      <div v-if="errorText" class="step-detail__block">
        <dt class="step-detail__label">{{ t('agentRuns.steps.error') }}</dt>
        <dd class="step-detail__value step-detail__error">{{ errorText }}</dd>
      </div>
    </dl>
    <ElButton
      v-if="!full && blocks.length > 0"
      link
      type="primary"
      :loading="load.loading"
      @click="showFull"
    >
      {{ t('agentRuns.steps.full') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.step-detail {
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
  padding: 4px 16px 8px 48px;

  &__blocks {
    display: grid;
    gap: 8px;
    width: 100%;
    margin: 0;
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

  &__error {
    font-size: 13px;
    color: var(--el-color-danger);
  }
}
</style>
