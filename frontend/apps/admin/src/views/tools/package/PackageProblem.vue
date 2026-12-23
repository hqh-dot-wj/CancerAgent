<script setup lang="ts">
import { ElAlert } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { packageIssues } from '@/api/packages';
import { toolProblemText } from '../problems';

/** 安装、升级、切换失败的原因；包不合规（PACKAGE_INVALID）时逐条列出问题（store-v1.md 7.2） */
defineOptions({ name: 'PackageProblem' });

const props = defineProps<{
  error: unknown;
}>();

const { t } = useI18n();
const lines = computed(() =>
  packageIssues(props.error).map(({ path, message }) =>
    path ? t('toolPackage.issue', { path, message }) : message,
  ),
);
</script>

<template>
  <ElAlert type="error" :title="toolProblemText(error)" :closable="false" show-icon>
    <ul v-if="lines.length > 0" class="package-problem">
      <li v-for="(line, index) in lines" :key="index">{{ line }}</li>
    </ul>
  </ElAlert>
</template>

<style scoped lang="scss">
.package-problem {
  padding-left: 16px;
  margin: 0;
  overflow-wrap: anywhere;
  list-style: disc;
}
</style>
