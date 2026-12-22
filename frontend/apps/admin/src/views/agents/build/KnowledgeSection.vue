<script setup lang="ts">
import { ElInput, ElRadio, ElRadioGroup } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { NO_HIT_TEXT_MAX_LENGTH } from '@/workflow/controls/bounds';
import FieldCollapse from '@/workflow/controls/FieldCollapse.vue';
import { configOp } from '@/workflow/controls/fieldPath';
import IssueFormItem from '@/workflow/controls/IssueFormItem.vue';
import KnowledgeBaseSelect from '@/workflow/controls/KnowledgeBaseSelect.vue';
import RetrievalOptionsFields from '@/workflow/controls/RetrievalOptionsFields.vue';
import type { ConfigPath, GraphOp } from '@/workflow/dsl/graph';
import {
  type AgentConfig,
  knowledgeBasesOp,
  type NoHitMode,
  noHitPolicyOp,
  noHitTextOf,
  OPTIONS_COLLAPSE,
} from './simpleShape';

/**
 * 「知识库」一组（智能体节点的自带检索）：知识库（清空时 knowledge 整个置为 null）、没检索到时、
 * 固定回复、检索参数（折叠，定位到里面的字段时自己展开）。检索查询放在「高级」里。
 * 改的是 nodeId 这个智能体节点。
 */
defineOptions({ name: 'KnowledgeSection' });

const props = defineProps<{
  nodeId: string;
  config: AgentConfig;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const OPTIONS_BASE: ConfigPath = ['knowledge', 'options'];
const NO_HIT_MODES: readonly NoHitMode[] = ['fixed_reply', 'allow_model'];

const { t } = useI18n();
const knowledge = computed(() => props.config.knowledge ?? null);
const kbIds = computed(() => knowledge.value?.kb_ids ?? []);
const mode = computed<NoHitMode>(() => knowledge.value?.no_hit_policy?.mode ?? 'fixed_reply');
const text = computed(() => noHitTextOf(knowledge.value?.no_hit_policy));

/** 换成「模型直接回答」再换回来时，恢复之前写的固定回复 */
const lastText = ref(text.value);
watch(text, (value) => {
  if (value) {
    lastText.value = value;
  }
});

function setKnowledgeBases(ids: string[]): void {
  emit('apply', knowledgeBasesOp(knowledge.value, ids, props.nodeId));
}

function setMode(value: unknown): void {
  const next = NO_HIT_MODES.find((item) => item === value);
  if (next && next !== mode.value) {
    emit('apply', noHitPolicyOp(next, lastText.value, props.nodeId));
  }
}

function setText(value: string): void {
  emit('apply', configOp(props.nodeId, ['knowledge', 'no_hit_policy', 'text'], value));
}
</script>

<template>
  <IssueFormItem
    :node-id="nodeId"
    path="/config/knowledge/kb_ids"
    :label="t('agentNodes.fields.knowledgeBases')"
  >
    <KnowledgeBaseSelect
      :model-value="kbIds"
      :placeholder="t('agentNodes.fields.knowledgeBases')"
      @update:model-value="setKnowledgeBases"
    />
  </IssueFormItem>
  <template v-if="knowledge">
    <IssueFormItem
      :node-id="nodeId"
      path="/config/knowledge/no_hit_policy/mode"
      :label="t('agentNodes.fields.noHitPolicy')"
    >
      <ElRadioGroup :model-value="mode" @update:model-value="setMode">
        <ElRadio v-for="item in NO_HIT_MODES" :key="item" :value="item">
          {{ t(`agentNodes.noHit.${item}`) }}
        </ElRadio>
      </ElRadioGroup>
    </IssueFormItem>
    <IssueFormItem
      v-if="mode === 'fixed_reply'"
      :node-id="nodeId"
      path="/config/knowledge/no_hit_policy/text"
      :label="t('agentNodes.fields.noHitText')"
    >
      <ElInput
        :model-value="text"
        type="textarea"
        :autosize="{ minRows: 2 }"
        :maxlength="NO_HIT_TEXT_MAX_LENGTH"
        :aria-label="t('agentNodes.fields.noHitText')"
        @update:model-value="setText"
      />
    </IssueFormItem>
    <FieldCollapse
      :name="OPTIONS_COLLAPSE"
      :title="t('agentNodes.fields.retrievalOptions')"
      class="knowledge-section__options"
    >
      <RetrievalOptionsFields
        :node-id="nodeId"
        :base="OPTIONS_BASE"
        :options="knowledge.options"
        @apply="emit('apply', $event)"
      />
    </FieldCollapse>
  </template>
</template>

<style scoped lang="scss">
.knowledge-section__options {
  margin-bottom: 18px;
}
</style>
