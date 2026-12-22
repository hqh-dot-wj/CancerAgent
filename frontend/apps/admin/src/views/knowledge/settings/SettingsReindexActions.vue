<script setup lang="ts">
import { ElMessage } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { type KnowledgeBaseOut, reindexKnowledgeBase } from '@/api/knowledge';
import ConfirmAction from '@/components/common/ConfirmAction.vue';

/**
 * 设置页签底部的「全部重建」「全部重新解析」，任何时候都在。确认框写后果：重新解析按库的设置提到
 * OCR、视觉模型的费用；两者都会让源文件里内容变了的手改段落被覆盖（knowledge-admin-v2.md 第 4 节）。
 */
defineOptions({ name: 'SettingsReindexActions' });

const props = defineProps<{
  kb: KnowledgeBaseOut;
}>();

const emit = defineEmits<{
  queued: [];
}>();

const { t } = useI18n();

const reparseMessage = computed(() => {
  const { allow_external_parse: external, figure_mode: figureMode } = props.kb;
  if (!external) {
    return t('kbBases.settings.reparseAllConfirm');
  }
  return figureMode === 'describe'
    ? t('kbBases.settings.reparseAllConfirmFigures')
    : t('kbBases.settings.reparseAllConfirmOcr');
});

async function reindex(reparse: boolean): Promise<void> {
  const { queued } = await reindexKnowledgeBase(props.kb.id, reparse);
  ElMessage.success(t('kbBases.settings.reindexQueued', { n: queued }));
  emit('queued');
}
</script>

<template>
  <ConfirmAction
    :label="t('kbBases.settings.reindex')"
    :message="t('kbBases.settings.reindexConfirm')"
    @confirm="reindex(false)"
  />
  <ConfirmAction
    :label="t('kbBases.settings.reparseAll')"
    :message="reparseMessage"
    @confirm="reindex(true)"
  />
</template>
