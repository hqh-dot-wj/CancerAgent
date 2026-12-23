<script setup lang="ts">
import { ElForm } from 'element-plus';
import { computed, inject, ref, toRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { LimitBounds } from '@/api/agents';
import { useAgentTools } from '@/views/agents/bindings/useAgentTools';
import { focusFieldIn } from '@/workflow/controls/fieldFocus';
import HistoryTurnsField from '@/workflow/controls/HistoryTurnsField.vue';
import ModelField from '@/workflow/controls/ModelField.vue';
import RunLimitsFields from '@/workflow/controls/RunLimitsFields.vue';
import type { GraphOp } from '@/workflow/dsl/graph';
import type { Graph, Issue } from '@/workflow/dsl/types';
import { DRAFT_EDITOR_KEY } from '@/workflow/editor/context';
import { provideIssueSource, useIssueMessage, useUnmatchedIssues } from '@/workflow/editor/issues';
import { agentModelCapability } from '@/workflow/nodes/agent/agentTools';
import StartInputsField from '@/workflow/nodes/start/StartInputsField.vue';
import AdvancedSection from './AdvancedSection.vue';
import AgentToolsSection from './AgentToolsSection.vue';
import KnowledgeSection from './KnowledgeSection.vue';
import PromptSection from './PromptSection.vue';
import { AGENT_NODE_ID, agentNodeOf, startNodeOf } from './simpleShape';
import SkillsSection from './SkillsSection.vue';
import ToolsSection from './ToolsSection.vue';

/**
 * 简单模式表单（admin-agent-v1.md 第 3.3 节）：只改简单形状里的字段，每次修改 emit 一个操作，
 * 由编排页签交给 editor.apply。版本页签的只读查看也用它（disabled，不给 issues，没有编辑器也能用），
 * 所以这里不取编辑器，只在有编辑器时借它的 staleFields 把改过的字段的问题灰显。
 * 字段下的问题按节点 id 和 JSON Pointer 对上（IssueFormItem），对不上的列在表单顶部。
 * disabled 交给 ElForm，下面的控件（含模板编辑器）都跟着它，子组件不再各自传 disabled。
 * 各段按节点 id 改智能体节点（画布的智能体面板也用它们），这里给的是简单形状固定的 agent。
 * 回复、结束节点在简单形状里固定，不显示。对外的 props、emits、expose 是契约，不改。
 * 「工具」（M2.3）、「技能」（M4.3）两组要页面提供的绑定上下文（provideAgentTools），没有时不放；
 * 「智能体工具」（M2.4）不要。绑了工具、技能或加了智能体工具时，模型只列能调工具的。
 */
defineOptions({ name: 'SimpleForm' });

const props = withDefaults(
  defineProps<{
    graph: Graph;
    disabled?: boolean;
    /** 显示在字段下的问题；只读查看不给 */
    issues?: readonly Issue[];
    /** 整次运行上限的可调范围；只读查看不给 */
    limitBounds?: LimitBounds | null;
  }>(),
  { disabled: false, issues: () => [], limitBounds: null },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const editor = inject(DRAFT_EDITOR_KEY, null);
const tools = useAgentTools();
provideIssueSource({ issues: toRef(props, 'issues'), staleFields: editor?.staleFields });
const unmatched = useUnmatchedIssues();
const issueMessage = useIssueMessage();

const root = ref<HTMLElement>();

const start = computed(() => startNodeOf(props.graph));
const agent = computed(() => agentNodeOf(props.graph));
const agentConfig = computed(() => agent.value?.config);
const chat = computed(() => props.graph.kind === 'chat');

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

/** 滚动到字段并聚焦（先展开它所在的折叠面板）；表单里没有这个字段时返回 false（编排页签据此把问题留在顶部） */
function focusField(nodeId: string | null, path: string | null): boolean {
  return focusFieldIn(root.value, nodeId, path);
}

defineExpose({ focusField });
</script>

<template>
  <div ref="root" class="simple-form">
    <ul v-if="unmatched.length > 0" class="simple-form__issues">
      <li
        v-for="(issue, index) in unmatched"
        :key="index"
        class="simple-form__issue"
        :class="`is-${issue.level}`"
      >
        {{ issueMessage(issue) }}
      </li>
    </ul>
    <ElForm v-if="agentConfig" label-position="top" :disabled="disabled" @submit.prevent>
      <section class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.model') }}</h3>
        <ModelField
          :node-id="AGENT_NODE_ID"
          :model="agentConfig.model"
          :fallbacks="agentConfig.fallback_models ?? []"
          :capability="agentModelCapability(agentConfig)"
          @apply="apply"
        />
      </section>
      <section class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.prompt') }}</h3>
        <PromptSection
          :graph="graph"
          :node-id="AGENT_NODE_ID"
          :config="agentConfig"
          :show-query="!chat"
          @apply="apply"
        />
      </section>
      <section class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.knowledge') }}</h3>
        <KnowledgeSection :node-id="AGENT_NODE_ID" :config="agentConfig" @apply="apply" />
      </section>
      <section v-if="tools" class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.tools') }}</h3>
        <ToolsSection :node-id="AGENT_NODE_ID" :config="agentConfig" @apply="apply" />
      </section>
      <section v-if="tools" class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.skills') }}</h3>
        <SkillsSection :node-id="AGENT_NODE_ID" :config="agentConfig" @apply="apply" />
      </section>
      <section class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.agentTools') }}</h3>
        <AgentToolsSection :node-id="AGENT_NODE_ID" :config="agentConfig" @apply="apply" />
      </section>
      <section v-if="start" class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.inputs') }}</h3>
        <StartInputsField :node-id="start.id" :inputs="start.config?.inputs" @apply="apply" />
      </section>
      <section v-if="chat" class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.conversation') }}</h3>
        <HistoryTurnsField
          :node-id="AGENT_NODE_ID"
          :value="agentConfig.history_turns"
          @apply="apply"
        />
      </section>
      <AdvancedSection
        :graph="graph"
        :node-id="AGENT_NODE_ID"
        :config="agentConfig"
        :show-query="chat"
        @apply="apply"
      >
        <h4 class="simple-form__subtitle">{{ t('agentNodes.groups.runLimits') }}</h4>
        <RunLimitsFields :limits="graph.limits" :bounds="limitBounds" @apply="apply" />
      </AdvancedSection>
    </ElForm>
  </div>
</template>

<style scoped lang="scss">
.simple-form {
  max-width: 880px;

  &__issues {
    padding: 8px 12px;
    margin: 0 0 16px;
    list-style: none;
    background: var(--el-fill-color-light);
    border-radius: var(--el-border-radius-base);
  }

  &__issue {
    font-size: 13px;
    line-height: 22px;

    &.is-error {
      color: var(--el-color-danger);
    }

    &.is-warning {
      color: var(--el-color-warning);
    }
  }

  &__group {
    margin-bottom: 8px;
  }

  &__title {
    margin: 0 0 12px;
    font-size: 15px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__subtitle {
    margin: 0 0 8px;
    font-size: 13px;
    font-weight: 500;
    color: var(--ap-text-secondary);
  }
}
</style>
