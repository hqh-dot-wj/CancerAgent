<script setup lang="ts">
import { ElForm } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { SKILL_INSTRUCTION_MAX_LENGTH, SKILL_LIMIT_SPECS } from '../../controls/bounds';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import LimitsFields from '../../controls/LimitsFields.vue';
import ModelField from '../../controls/ModelField.vue';
import TemplateField from '../../controls/TemplateField.vue';
import VariableSelect from '../../controls/VariableSelect.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { Ref as VarRef, VarType } from '../../dsl/types';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import { defaultSkillConfig } from './defaults';
import SkillBindingField from './SkillBindingField.vue';
import SkillOutputFields from './SkillOutputFields.vue';

/**
 * 技能节点的配置面板正文（store-v1.md 11.1、12.3）：技能、模型（没有备用模型；技能是当函数交给模型的，
 * 只列能调工具的，设了结构化输出时还要能出结构化结果）、说明（作为用户消息）、输入文件（引用上游的文件，
 * 可以不选）、上限、结构化输出。修改一律 emit；disabled 时只读，不 emit。换了节点整个面板重建。
 */
defineOptions({ name: 'SkillPanel' });

const props = defineProps<NodePanelProps<'skill'>>();

const emit = defineEmits<NodePanelEmits>();

const INSTRUCTION: ConfigPath = ['instruction'];
const FILE_TYPES: readonly VarType[] = ['file', 'array[file]'];

const { t } = useI18n();
/** 缺了 config 时按默认值显示（同后端） */
const config = computed(() => props.node.config ?? defaultSkillConfig());

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

function setFiles(value: VarRef | null): void {
  apply(configOp(props.node.id, ['files'], value));
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="skill-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <SkillBindingField :node-id="node.id" :value="config.skill_binding_id" @apply="apply" />
    <ModelField
      :node-id="node.id"
      :model="config.model"
      capability="tool_call"
      :json-output="Boolean(config.output_schema)"
      @apply="apply"
    />
    <TemplateField
      :graph="graph"
      :node-id="node.id"
      :path="INSTRUCTION"
      :label="t('agentNodes.fields.skillInstruction')"
      :value="config.instruction"
      :max-length="SKILL_INSTRUCTION_MAX_LENGTH"
      multiline
      @apply="apply"
    />
    <IssueFormItem
      :node-id="node.id"
      path="/config/files"
      :label="t('agentNodes.fields.skillFiles')"
    >
      <VariableSelect
        :model-value="config.files ?? null"
        :graph="graph"
        :node-id="node.id"
        :types="FILE_TYPES"
        :aria-label="t('agentNodes.fields.skillFiles')"
        @update:model-value="setFiles"
      />
    </IssueFormItem>
    <LimitsFields
      :node-id="node.id"
      :limits="config.limits"
      :specs="SKILL_LIMIT_SPECS"
      @apply="apply"
    />
    <SkillOutputFields :node-id="node.id" :schema="config.output_schema" @apply="apply" />
  </ElForm>
</template>
