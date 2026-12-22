<script setup lang="ts">
import { ElButton, ElTag } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { RunVariableOut } from '@/api/agentRuns';
import StatusTag from '@/components/common/StatusTag.vue';
import { varTypeLabelKey } from '@/workflow/controls/labels';
import { foldText, formatValue } from './runFormat';

/**
 * 变量面板的一项（admin-agent-v1.md 第 5.5 节）：名字、类型标签、值的预览（字符串原样，其余是格式化的 JSON）。
 * 长值折叠，「展开」看完整的预览；服务端截断过的标「已截断」。
 */
const props = defineProps<{ variable: RunVariableOut }>();

const { t } = useI18n();
const expanded = ref(false);
const text = computed(() => formatValue(props.variable.value));
const folded = computed(() => foldText(text.value));
const shown = computed(() => (expanded.value ? text.value : folded.value.text));
</script>

<template>
  <div class="variable-item">
    <dt class="variable-item__head">
      <span class="variable-item__name">{{ variable.name }}</span>
      <ElTag v-if="variable.type" size="small" type="info" disable-transitions>
        {{ t(varTypeLabelKey(variable.type)) }}
      </ElTag>
      <StatusTag
        v-if="variable.truncated"
        tone="warning"
        :label="t('agentRuns.variables.truncated')"
      />
    </dt>
    <dd class="variable-item__value">
      <pre class="variable-item__pre">{{ shown }}</pre>
      <ElButton v-if="folded.folded" link type="primary" @click="expanded = !expanded">
        {{ expanded ? t('agentRuns.variables.collapse') : t('agentRuns.variables.expand') }}
      </ElButton>
    </dd>
  </div>
</template>

<style scoped lang="scss">
.variable-item {
  display: grid;
  gap: 4px;

  &__head {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }

  &__name {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 13px;
    color: var(--ap-text-primary);
  }

  &__value {
    display: grid;
    gap: 2px;
    justify-items: start;
    min-width: 0;
    margin: 0;
  }

  &__pre {
    box-sizing: border-box;
    width: 100%;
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
