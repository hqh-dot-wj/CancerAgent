<script setup lang="ts">
import { ElForm, ElInputNumber } from 'element-plus';
import { computed, inject, nextTick, type Ref, ref, toRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { LimitBounds } from '@/api/agents';
import { HISTORY_TURNS_MAX } from '@/workflow/controls/bounds';
import FieldDeclEditor from '@/workflow/controls/FieldDeclEditor.vue';
import { collapsesAround, findFieldElement, revealField } from '@/workflow/controls/fieldFocus';
import IssueFormItem from '@/workflow/controls/IssueFormItem.vue';
import ModelField from '@/workflow/controls/ModelField.vue';
import type { GraphOp } from '@/workflow/dsl/graph';
import type { Graph, Issue } from '@/workflow/dsl/types';
import { DRAFT_EDITOR_KEY } from '@/workflow/editor/context';
import { provideIssueSource, useIssueMessage, useUnmatchedIssues } from '@/workflow/editor/issues';
import AdvancedSection from './AdvancedSection.vue';
import KnowledgeSection from './KnowledgeSection.vue';
import PromptSection from './PromptSection.vue';
import {
  ADVANCED_COLLAPSE,
  AGENT_NODE_ID,
  agentNodeOf,
  agentOp,
  INPUTS_BASE,
  OPTIONS_COLLAPSE,
  START_INPUT_PREFIX,
  START_INPUT_TYPES,
  START_RESERVED_NAMES,
  startNodeOf,
} from './simpleShape';

/**
 * 简单模式表单（admin-agent-v1.md 第 3.3 节）：只改简单形状里的字段，每次修改 emit 一个操作，
 * 由编排页签交给 editor.apply。版本页签的只读查看也用它（disabled，不给 issues，没有编辑器也能用），
 * 所以这里不取编辑器，只在有编辑器时借它的 staleFields 把改过的字段的问题灰显。
 * 字段下的问题按节点 id 和 JSON Pointer 对上（IssueFormItem），对不上的列在表单顶部。
 * disabled 交给 ElForm，下面的控件（含模板编辑器）都跟着它，子组件不再各自传 disabled。
 * 回复、结束节点在简单形状里固定，不显示。对外的 props、emits、expose 是契约，不改。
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
provideIssueSource({ issues: toRef(props, 'issues'), staleFields: editor?.staleFields });
const unmatched = useUnmatchedIssues();
const issueMessage = useIssueMessage();

const root = ref<HTMLElement>();
const advancedOpen = ref(false);
const optionsOpen = ref(false);

const start = computed(() => startNodeOf(props.graph));
const agent = computed(() => agentNodeOf(props.graph));
const agentConfig = computed(() => agent.value?.config);
const inputs = computed(() => start.value?.config?.inputs ?? []);
const chat = computed(() => props.graph.kind === 'chat');

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

const COLLAPSE_FLAGS: Readonly<Record<string, Ref<boolean>>> = {
  [ADVANCED_COLLAPSE]: advancedOpen,
  [OPTIONS_COLLAPSE]: optionsOpen,
};

/** 滚动到字段并聚焦；表单里没有这个字段时返回 false（编排页签据此把问题留在顶部） */
function focusField(nodeId: string | null, path: string | null): boolean {
  const field = root.value ? findFieldElement(root.value, nodeId, path) : null;
  if (!field) {
    return false;
  }
  for (const name of collapsesAround(field)) {
    const flag = COLLAPSE_FLAGS[name];
    if (flag) {
      flag.value = true;
    }
  }
  void nextTick(() => revealField(field));
  return true;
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
          @apply="apply"
        />
      </section>
      <section class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.prompt') }}</h3>
        <PromptSection :graph="graph" :kind="graph.kind" :config="agentConfig" @apply="apply" />
      </section>
      <section class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.knowledge') }}</h3>
        <KnowledgeSection v-model:options-open="optionsOpen" :config="agentConfig" @apply="apply" />
      </section>
      <section v-if="start" class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.inputs') }}</h3>
        <IssueFormItem :node-id="start.id" path="/config/inputs">
          <FieldDeclEditor
            :node-id="start.id"
            :base="INPUTS_BASE"
            :fields="inputs"
            :types="START_INPUT_TYPES"
            :reserved="START_RESERVED_NAMES"
            :name-prefix="START_INPUT_PREFIX"
            @apply="apply"
          />
        </IssueFormItem>
      </section>
      <section v-if="chat" class="simple-form__group">
        <h3 class="simple-form__title">{{ t('agentNodes.groups.conversation') }}</h3>
        <IssueFormItem
          :node-id="AGENT_NODE_ID"
          path="/config/history_turns"
          :label="t('agentNodes.fields.historyTurns')"
        >
          <ElInputNumber
            :model-value="agentConfig.history_turns ?? 0"
            :min="0"
            :max="HISTORY_TURNS_MAX"
            :precision="0"
            :value-on-clear="0"
            :aria-label="t('agentNodes.fields.historyTurns')"
            controls-position="right"
            @change="apply(agentOp(['history_turns'], $event ?? 0))"
          />
        </IssueFormItem>
      </section>
      <AdvancedSection
        v-model:open="advancedOpen"
        :graph="graph"
        :kind="graph.kind"
        :config="agentConfig"
        :limit-bounds="limitBounds"
        @apply="apply"
      />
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
}
</style>
