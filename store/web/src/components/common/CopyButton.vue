<script setup lang="ts">
import { CopyDocument } from '@element-plus/icons-vue';
import { ElButton, ElMessage } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { copyText } from '@/utils/clipboard';

/** 复制按钮，跟在主机名、链接、哈希这类要原样带走的内容后面 */
const props = defineProps<{
  text: string;
  /** 复制的是什么，给读屏和悬停提示用，如「复制主机名」 */
  label: string;
}>();

const { t } = useI18n();

async function copy(): Promise<void> {
  if (await copyText(props.text)) {
    ElMessage.success(t('common.copied'));
  } else {
    ElMessage.error(t('common.copyFailed'));
  }
}
</script>

<template>
  <ElButton
    link
    type="primary"
    :icon="CopyDocument"
    :aria-label="label"
    :title="label"
    @click="copy"
  />
</template>
