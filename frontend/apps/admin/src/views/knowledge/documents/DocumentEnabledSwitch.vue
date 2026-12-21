<script setup lang="ts">
import { ElMessage, ElSwitch } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { type DocumentOut, setDocumentEnabled } from '@/api/knowledgeDocuments';
import { showProblem } from '@/api/problem';

/**
 * 启用列：有 edit 时是开关，只有已就绪的行能切换；没有 edit 时只显示短词。
 * 切换成功后通知父组件刷新本页（开关显示跟着新数据走）。
 */
const props = defineProps<{
  kbId: string;
  document: Partial<DocumentOut>;
  editable: boolean;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const saving = ref(false);
const enabled = computed(() => props.document.enabled === true);
const toggleable = computed(() => props.document.status === 'ready');

async function toggle(): Promise<boolean> {
  const id = props.document.id;
  if (!id) {
    return false;
  }
  const next = !enabled.value;
  saving.value = true;
  try {
    await setDocumentEnabled(props.kbId, id, next);
    ElMessage.success(t(next ? 'kbDocuments.toast.enabled' : 'kbDocuments.toast.disabled'));
    emit('changed');
    return true;
  } catch (error) {
    showProblem(error);
    return false;
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <!-- 点开关不冒泡到行，不会顺带打开详情 -->
  <span v-if="editable" class="document-enabled" @click.stop>
    <ElSwitch
      :model-value="enabled"
      :disabled="!toggleable"
      :loading="saving"
      :before-change="toggle"
      :aria-label="t('kbDocuments.fields.enabled')"
    />
  </span>
  <template v-else>
    {{ enabled ? t('kbDocuments.state.enabled') : t('kbDocuments.state.disabled') }}
  </template>
</template>

<style scoped lang="scss">
.document-enabled {
  display: inline-flex;
  align-items: center;
}
</style>
