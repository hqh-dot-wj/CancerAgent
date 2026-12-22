<script setup lang="ts">
import { WarningFilled } from '@element-plus/icons-vue';
import { ElIcon } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ToolhubWarning } from '@/api/tools';
import { toolWarningText } from './operationHints';

/** 工具级的提示：操作超过上限只取了一部分、不合规的定义被跳过（连接测试结果、连接卡片共用） */
defineOptions({ name: 'ToolWarnings' });

const props = defineProps<{
  warnings: readonly ToolhubWarning[];
}>();

const i18n = useI18n();
const lines = computed(() => props.warnings.map((warning) => toolWarningText(warning, i18n)));
</script>

<template>
  <ul v-if="lines.length > 0" class="tool-warnings">
    <li v-for="(line, index) in lines" :key="index" class="tool-warnings__item">
      <ElIcon class="tool-warnings__icon"><WarningFilled /></ElIcon>
      <span>{{ line }}</span>
    </li>
  </ul>
</template>

<style scoped lang="scss">
.tool-warnings {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 0;
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
  color: var(--el-color-warning-dark-2);
  list-style: none;

  &__item {
    display: flex;
    gap: 6px;
    align-items: flex-start;
  }

  &__icon {
    flex: none;
    margin-top: 3px;
  }
}
</style>
