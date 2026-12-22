<script setup lang="ts">
import { Close } from '@element-plus/icons-vue';
import { ElButton, ElForm } from 'element-plus';
import { computed, inject, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { LimitBounds } from '@/api/agents';
import { focusFieldIn } from '../controls/fieldFocus';
import FieldGroup from '../controls/FieldGroup.vue';
import RunLimitsFields from '../controls/RunLimitsFields.vue';
import type { GraphOp } from '../dsl/graph';
import type { Graph, Issue } from '../dsl/types';
import { DRAFT_EDITOR_KEY } from '../editor/context';
import { provideIssueSource } from '../editor/issues';
import ConversationVariables from './ConversationVariables.vue';
import UnmatchedIssues from './UnmatchedIssues.vue';

/**
 * 流程设置（admin-agent-v1.md 第 4.4 节）：整张图的设置，在画布右侧的配置区打开，和节点面板互斥。
 * 对话型有会话变量和运行上限两组，任务型只有运行上限（不另起标题）。只读时整份 disabled。
 * 问题：整张图的、路径在 /limits、/conversation_variables 下的挂在字段下，其余列在顶部。
 */
defineOptions({ name: 'GraphSettings' });

const props = withDefaults(
  defineProps<{
    graph: Graph;
    readonly: boolean;
    issues?: readonly Issue[];
    limitBounds?: LimitBounds | null;
  }>(),
  { issues: () => [], limitBounds: null },
);

const emit = defineEmits<{ apply: [op: GraphOp]; close: [] }>();

const SETTINGS_PATHS = ['/limits', '/conversation_variables'];

const { t } = useI18n();
const editor = inject(DRAFT_EDITOR_KEY, null);
const body = ref<HTMLElement>();
const chat = computed(() => props.graph.kind === 'chat');

const settingsIssues = computed(() =>
  props.issues.filter(
    (issue) =>
      !issue.node_id &&
      SETTINGS_PATHS.some(
        (prefix) => issue.path === prefix || issue.path?.startsWith(`${prefix}/`),
      ),
  ),
);
provideIssueSource({ issues: settingsIssues, staleFields: editor?.staleFields });

function apply(op: GraphOp): void {
  if (!props.readonly) {
    emit('apply', op);
  }
}

function focusField(nodeId: string | null, path: string | null): boolean {
  return focusFieldIn(body.value, nodeId, path);
}

defineExpose({ focusField });
</script>

<template>
  <section class="graph-settings" tabindex="-1">
    <header class="graph-settings__header">
      <h2 class="graph-settings__title">{{ t('agentCanvas.toolbar.settings') }}</h2>
      <ElButton :icon="Close" text circle :aria-label="t('common.close')" @click="emit('close')" />
    </header>
    <div ref="body" class="graph-settings__body">
      <UnmatchedIssues />
      <ElForm label-position="top" :disabled="readonly" @submit.prevent>
        <template v-if="chat">
          <FieldGroup :title="t('agentCanvas.settings.variables')">
            <ConversationVariables :variables="graph.conversation_variables ?? []" @apply="apply" />
          </FieldGroup>
          <FieldGroup :title="t('agentCanvas.settings.limits')">
            <RunLimitsFields :limits="graph.limits" :bounds="limitBounds" @apply="apply" />
          </FieldGroup>
        </template>
        <RunLimitsFields v-else :limits="graph.limits" :bounds="limitBounds" @apply="apply" />
      </ElForm>
    </div>
  </section>
</template>

<style scoped lang="scss">
.graph-settings {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  outline: none;

  &__header {
    display: flex;
    flex: none;
    align-items: center;
    justify-content: space-between;
    padding: 12px 16px;
    border-bottom: 1px solid var(--ap-border-color);
  }

  &__title {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__body {
    flex: 1;
    min-height: 0;
    padding: 16px;
    overflow: auto;
  }
}
</style>
