<script setup lang="ts">
import { ElSwitch } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { FIELD_DECL_MAX } from '../../controls/bounds';
import { JSON_FIELD_TYPES } from '../../controls/fieldDecl';
import FieldDeclEditor from '../../controls/FieldDeclEditor.vue';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { FieldDecl, NodeConfigOf } from '../../dsl/types';

/**
 * 技能节点的「结构化输出」（config.output_schema，store-v1.md 11.1）：打开后声明字段，合成一个对象放进 data 输出；
 * 类型、最多几个同大模型节点的 JSON 字段，字段在 data 里，没有保留名。关掉是 null，再打开时恢复之前声明的字段。
 */
defineOptions({ name: 'SkillOutputFields' });

const props = defineProps<{
  nodeId: string;
  schema: NodeConfigOf<'skill'>['output_schema'];
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const FIELDS_BASE: ConfigPath = ['output_schema', 'fields'];

const { t } = useI18n();
const enabled = computed(() => Boolean(props.schema));
const fields = computed<readonly FieldDecl[]>(() => props.schema?.fields ?? []);

const lastFields = ref<readonly FieldDecl[]>(fields.value);
watch(fields, (value) => {
  if (value.length > 0) {
    lastFields.value = value;
  }
});

function toggle(on: boolean): void {
  const schema = on ? { fields: [...lastFields.value] } : null;
  emit('apply', configOp(props.nodeId, ['output_schema'], schema));
}
</script>

<template>
  <IssueFormItem
    :node-id="nodeId"
    path="/config/output_schema"
    :label="t('agentNodes.fields.structuredOutput')"
  >
    <ElSwitch
      :model-value="enabled"
      :aria-label="t('agentNodes.fields.structuredOutput')"
      @update:model-value="toggle(Boolean($event))"
    />
  </IssueFormItem>
  <IssueFormItem v-if="enabled" :node-id="nodeId" path="/config/output_schema/fields">
    <FieldDeclEditor
      :node-id="nodeId"
      :base="FIELDS_BASE"
      :fields="fields"
      :types="JSON_FIELD_TYPES"
      :max="FIELD_DECL_MAX"
      @apply="emit('apply', $event)"
    />
  </IssueFormItem>
</template>
