<script setup lang="ts">
import { Delete, Plus } from '@element-plus/icons-vue';
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  defaultEditable,
  defaultFits,
  FIELD_NAME_MAX_LENGTH,
  maskFieldName,
  nameProblems,
  uniqueFieldName,
} from '../controls/fieldDecl';
import FieldDefaultInput from '../controls/FieldDefaultInput.vue';
import IssueFormItem from '../controls/IssueFormItem.vue';
import { VAR_TYPES, varTypeLabelKey } from '../controls/labels';
import type { GraphOp } from '../dsl/graph';
import type { ConstValue, ConversationVariable, VarType } from '../dsl/types';

/**
 * 会话变量（流程设置，只有对话型，admin-agent-v1.md 第 4.4 节）：每行名字、类型、默认值（只能是常量），
 * 最多 20 个。名字用输入掩码，重名就地标红；换类型时对不上新类型的默认值清掉。
 * 每次修改 emit 整个列表（graph.conversationVariables）；问题按 /conversation_variables/{i}/… 对上。
 * 只读交给外面 ElForm 的 disabled。
 */
defineOptions({ name: 'ConversationVariables' });

const props = defineProps<{ variables: readonly ConversationVariable[] }>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const VARIABLES_MAX = 20;
const NAME_PREFIX = 'var';
/** 文件不能是常量，会话变量不用文件类型 */
const TYPES: readonly VarType[] = VAR_TYPES.filter((type) => !type.includes('file'));
const COLUMNS = ['name', 'type', 'default'] as const;

const { t } = useI18n();
const problems = computed(() => nameProblems(props.variables, []));
const full = computed(() => props.variables.length >= VARIABLES_MAX);

function pointer(index: number, key: string): string {
  return `/conversation_variables/${index}/${key}`;
}

function save(variables: readonly ConversationVariable[]): void {
  emit('apply', { type: 'graph.conversationVariables', value: variables });
}

function update(index: number, patch: Partial<ConversationVariable>): void {
  save(props.variables.map((item, at) => (at === index ? { ...item, ...patch } : item)));
}

function retype(index: number, type: VarType): void {
  const current = props.variables[index]?.default ?? null;
  update(index, { type, default: current && defaultFits(current.value, type) ? current : null });
}

function add(): void {
  save([
    ...props.variables,
    { name: uniqueFieldName(NAME_PREFIX, props.variables), type: 'string' },
  ]);
}

function remove(index: number): void {
  save(props.variables.filter((_, at) => at !== index));
}

function nameError(index: number): string {
  const problem = problems.value.get(index);
  return problem ? t(`agentNodes.fieldDecl.${problem}`) : '';
}

function setDefault(index: number, value: ConstValue | null): void {
  update(index, { default: value });
}
</script>

<template>
  <div class="conversation-variables">
    <div v-if="variables.length > 0" class="conversation-variables__grid" role="table">
      <div
        v-for="key in COLUMNS"
        :key="key"
        class="conversation-variables__head"
        role="columnheader"
      >
        {{ t(`agentNodes.fieldDecl.${key}`) }}
      </div>
      <span class="conversation-variables__head" />
      <div
        v-for="(variable, index) in variables"
        :key="index"
        class="conversation-variables__row"
        role="row"
      >
        <IssueFormItem
          :node-id="null"
          :path="pointer(index, 'name')"
          :local-error="nameError(index)"
        >
          <ElInput
            :model-value="variable.name"
            :maxlength="FIELD_NAME_MAX_LENGTH"
            :aria-label="t('agentNodes.fieldDecl.name')"
            @update:model-value="update(index, { name: maskFieldName($event) })"
          />
        </IssueFormItem>
        <IssueFormItem :node-id="null" :path="pointer(index, 'type')">
          <ElSelect
            :model-value="variable.type"
            :aria-label="t('agentNodes.fieldDecl.type')"
            @update:model-value="retype(index, $event)"
          >
            <ElOption
              v-for="type in TYPES"
              :key="type"
              :value="type"
              :label="t(varTypeLabelKey(type))"
            />
          </ElSelect>
        </IssueFormItem>
        <IssueFormItem :node-id="null" :path="pointer(index, 'default')">
          <FieldDefaultInput
            v-if="defaultEditable(variable.type)"
            :type="variable.type"
            :model-value="variable.default"
            :aria-label="t('agentNodes.fieldDecl.default')"
            @update:model-value="setDefault(index, $event)"
          />
        </IssueFormItem>
        <ElButton
          class="conversation-variables__remove"
          :icon="Delete"
          text
          :aria-label="t('agentNodes.fieldDecl.remove')"
          @click="remove(index)"
        />
      </div>
    </div>
    <p v-else class="conversation-variables__empty">
      {{ t('agentCanvas.settings.emptyVariables') }}
    </p>
    <!-- 没满时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
    <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
      {{ t('agentNodes.fieldDecl.add') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.conversation-variables {
  &__grid {
    display: grid;
    grid-template-columns: minmax(96px, 1fr) 128px minmax(96px, 1fr) 32px;
    gap: 0 8px;
  }

  &__row {
    display: contents;
  }

  &__head {
    padding-bottom: 4px;
    font-size: 12px;
    line-height: 20px;
    color: var(--ap-text-secondary);
  }

  &__remove {
    align-self: start;
  }

  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }
}
</style>
