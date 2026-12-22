<script setup lang="ts">
import { WarningFilled } from '@element-plus/icons-vue';
import { ElIcon, ElTooltip, type TooltipTriggerType } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { type Translator, warningText } from './parseReportFormat';

/**
 * 文档表里的告警图标：列表接口带回的告警码（parse_report.warnings）不为空时出现，
 * 悬停或聚焦时列出翻成文案的告警；没有告警时不渲染。完整的解析报告在详情抽屉里。
 */
const props = defineProps<{
  /** 列定义收集时会拿空行调插槽，可能缺省 */
  warnings?: readonly string[];
}>();

/** 图标可以用 Tab 聚焦，聚焦时也展开 */
const TRIGGERS: TooltipTriggerType[] = ['hover', 'focus'];

const { t } = useI18n();
const translator: Translator = { t: (key, named) => t(key, named) };
const lines = computed(() => (props.warnings ?? []).map((code) => warningText(code, translator)));
</script>

<template>
  <ElTooltip
    v-if="lines.length > 0"
    :trigger="TRIGGERS"
    placement="top"
    popper-class="document-warnings__tooltip"
  >
    <template #content>
      <ul class="document-warnings__list">
        <li v-for="(line, index) in lines" :key="index">{{ line }}</li>
      </ul>
    </template>
    <ElIcon
      class="document-warnings"
      role="img"
      tabindex="0"
      :aria-label="t('kbDocuments.detail.warnings')"
    >
      <WarningFilled />
    </ElIcon>
  </ElTooltip>
</template>

<style scoped lang="scss">
.document-warnings {
  flex: none;
  font-size: 16px;
  color: var(--el-color-warning);
  cursor: help;
}

:global(.document-warnings__tooltip) {
  max-width: 360px;
}

.document-warnings__list {
  padding: 0;
  margin: 0;
  line-height: 1.5;
  overflow-wrap: anywhere;
  list-style: none;
}
</style>
