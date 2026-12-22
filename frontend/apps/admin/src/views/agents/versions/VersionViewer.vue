<script setup lang="ts">
import { ElButton, ElDialog, vLoading } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type AgentOut,
  type AgentVersionDetailOut,
  type AgentVersionOut,
  getAgentVersion,
} from '@/api/agents';
import { problemMessage } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import SimpleForm from '../build/SimpleForm.vue';
import { agentAllows } from '../tabs';
import RestoreDraftAction from './RestoreDraftAction.vue';

/**
 * 历史版本的只读查看（admin-agent-v1.md 第 6 节）：全屏弹窗，按 GET …/versions/{id} 取图。
 * 简单形状显示只读表单，不给 issues（草稿的问题和这个版本无关）；自定义形状在 M2.1 只有一句空态，
 * M2.2 换成只读画布。右上角「覆盖草稿」要 edit，成功后关掉弹窗并 emit restored。
 */
defineOptions({ name: 'VersionViewer' });

const props = defineProps<{
  agent: AgentOut;
  version: AgentVersionOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{ restored: [] }>();

const { t } = useI18n();
const detail = shallowRef<AgentVersionDetailOut>();
const load = useLatestLoad();
const canRestore = computed(() => agentAllows(props.agent, 'edit'));

function reload(): Promise<void> {
  const versionId = props.version.id;
  return load.run(
    (signal) => getAgentVersion(props.agent.id, versionId, signal),
    (next) => {
      detail.value = next;
    },
  );
}

watch(
  () => [visible.value, props.version.id] as const,
  ([open]) => {
    if (open) {
      detail.value = undefined;
      void reload();
    }
  },
  { immediate: true },
);

function onRestored(): void {
  visible.value = false;
  emit('restored');
}
</script>

<template>
  <ElDialog v-model="visible" fullscreen append-to-body destroy-on-close>
    <template #header="{ titleId }">
      <div class="version-viewer__header">
        <h2 :id="titleId" class="version-viewer__title">
          {{ t('agentVersions.version', { version: version.version }) }}
        </h2>
        <StatusTag v-if="version.is_current" tone="success" :label="t('agentVersions.current')" />
        <RestoreDraftAction
          v-if="canRestore"
          class="version-viewer__restore"
          :agent-id="agent.id"
          :version="version"
          @restored="onRestored"
        />
      </div>
    </template>
    <div v-loading="load.loading" class="version-viewer">
      <EmptyState v-if="load.failed" :text="problemMessage(load.error)">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
      <template v-else-if="detail">
        <SimpleForm v-if="detail.shape === 'simple'" :graph="detail.graph" disabled />
        <EmptyState v-else :text="t('agentVersions.viewer.customShape')" />
      </template>
    </div>
  </ElDialog>
</template>

<style scoped lang="scss">
.version-viewer {
  max-width: 960px;
  min-height: 240px;
  margin: 0 auto;

  &__header {
    display: flex;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }

  &__title {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ap-text-primary);
  }

  // 关闭按钮在标题栏最右（ElDialog 已给它留出位置），覆盖草稿挨着它
  &__restore {
    margin-left: auto;
  }
}
</style>
