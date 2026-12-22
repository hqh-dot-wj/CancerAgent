<script setup lang="ts">
import { ElDescriptions, ElDescriptionsItem, ElTag, ElTooltip } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { type ParseSummary, type Translator, warningText } from './parseReportFormat';
import { REPORT_COLUMNS, reportItems } from './reportItems';

/** 文档详情里的解析报告：各格见 reportItems（带构成的格子悬停可看），告警翻成文案排在最后 */
defineOptions({ name: 'DocumentReport' });

const props = defineProps<{
  report: ParseSummary;
}>();

const { t } = useI18n();
const translator: Translator = { t: (key, named) => t(key, named) };
const items = computed(() => reportItems(props.report, translator));
</script>

<template>
  <ElDescriptions :column="REPORT_COLUMNS" border>
    <ElDescriptionsItem v-for="item in items" :key="item.key" :label="item.label" :span="item.span">
      <ElTooltip v-if="item.detail" :content="item.detail" placement="top">
        <span class="document-report__explained" tabindex="0">{{ item.value }}</span>
      </ElTooltip>
      <template v-else>{{ item.value }}</template>
    </ElDescriptionsItem>
    <ElDescriptionsItem
      v-if="report.warnings.length > 0"
      :label="t('kbDocuments.detail.warnings')"
      :span="REPORT_COLUMNS"
    >
      <span class="document-drawer__warnings">
        <ElTag v-for="warning in report.warnings" :key="warning" type="warning" size="small">
          {{ warningText(warning, translator) }}
        </ElTag>
      </span>
    </ElDescriptionsItem>
  </ElDescriptions>
</template>

<style scoped lang="scss">
.document-report__explained {
  cursor: help;
  border-bottom: 1px dashed var(--el-border-color);
}

// 类名沿用抽屉的，测试与样式按它找告警
.document-drawer__warnings {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
}
</style>
