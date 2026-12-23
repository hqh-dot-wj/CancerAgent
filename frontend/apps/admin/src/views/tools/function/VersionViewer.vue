<script setup lang="ts">
import { ElButton, ElDialog, vLoading } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type FunctionVersionItem,
  type FunctionVersionOut,
  getFunctionVersion,
} from '@/api/toolFunctions';
import CodeEditor from '@/components/code/CodeEditor.vue';
import EmptyState from '@/components/common/EmptyState.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { SOURCE_MAX_LENGTH } from './functionForm';

/** 「查看代码」（要 tool.manage）：打开时拉这个版本（GET …/versions/{id}，含代码），只读显示 */
defineOptions({ name: 'FunctionVersionViewer' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  toolId: string;
  version: FunctionVersionItem | null;
}>();

const { t } = useI18n();
const detail = shallowRef<FunctionVersionOut | null>(null);
const load = useLatestLoad();
const title = computed(() =>
  props.version ? t('tools.function.version', { version: props.version.number }) : '',
);

function reload(): void {
  const versionId = props.version?.id;
  detail.value = null;
  if (versionId) {
    void load.run(
      (signal) => getFunctionVersion(props.toolId, versionId, signal),
      (next) => {
        detail.value = next;
      },
    );
  }
}

watch(
  () => [visible.value, props.version?.id] as const,
  ([open]) => {
    if (open) {
      reload();
    }
  },
  { immediate: true },
);
</script>

<template>
  <ElDialog
    v-model="visible"
    class="version-viewer"
    :title="title"
    width="880px"
    append-to-body
    destroy-on-close
  >
    <div v-loading="load.loading" class="version-viewer__body">
      <CodeEditor
        v-if="detail"
        :model-value="detail.source"
        language="python"
        :max-length="SOURCE_MAX_LENGTH"
        :aria-label="title"
        disabled
      />
      <EmptyState v-else-if="load.failed" :text="t('common.loadFailed')">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
    </div>
  </ElDialog>
</template>

<style scoped lang="scss">
.version-viewer__body {
  min-height: 160px;

  :deep(.code-editor .cm-editor) {
    max-height: 65vh;
  }
}
</style>
