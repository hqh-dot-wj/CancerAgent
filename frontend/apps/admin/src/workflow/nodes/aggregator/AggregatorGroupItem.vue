<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { FIELD_NAME_MAX_LENGTH, maskFieldName } from '../../controls/fieldDecl';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import VariableSelect from '../../controls/VariableSelect.vue';
import type { ConfigPath } from '../../dsl/graph';
import type { Graph, Ref as VarRef } from '../../dsl/types';
import {
  AGGREGATE_MODES,
  type AggregatorGroup,
  AGGREGATOR_REFS_MAX,
  type RefTypeOf,
  refTypes,
  withRef,
} from './groups';

/**
 * 聚合节点的一组：组名（掩码同字段名，重名由面板查出）、方式、变量。已选的变量一行一个，清除就是删掉这一个；
 * 末尾一个空的变量选择，选中就加在最后，满 10 个时不再出现。第一个变量定下类型，后面的只列同类型的；
 * 「全部收集」不列数组。类型对不上的已选变量照样显示，控件标红（VariableSelect）。
 * 问题按 /config/groups/<i> 下的 name、mode、refs、refs/<j> 对上。
 */
defineOptions({ name: 'AggregatorGroupItem' });

const props = withDefaults(
  defineProps<{
    graph: Graph;
    nodeId: string;
    index: number;
    group: AggregatorGroup;
    typeOf: RefTypeOf;
    nameError?: string;
    removable?: boolean;
  }>(),
  { nameError: '', removable: true },
);

const emit = defineEmits<{ apply: [path: ConfigPath, value: unknown]; remove: [] }>();

const { t } = useI18n();
const base = computed(() => `/config/groups/${props.index}`);
const refs = computed(() => props.group.refs ?? []);
const canAdd = computed(() => refs.value.length < AGGREGATOR_REFS_MAX);

function typesAt(at: number) {
  return refTypes(props.group, at, props.typeOf);
}

function setName(raw: string): void {
  emit('apply', [props.index, 'name'], maskFieldName(raw));
}

function setMode(value: unknown): void {
  const mode = AGGREGATE_MODES.find((item) => item === value);
  if (mode && mode !== props.group.mode) {
    emit('apply', [props.index, 'mode'], mode);
  }
}

function setRef(at: number, value: VarRef | null): void {
  emit('apply', [props.index, 'refs'], withRef(refs.value, at, value));
}

function addRef(value: VarRef | null): void {
  if (value) {
    emit('apply', [props.index, 'refs'], [...refs.value, value]);
  }
}

function remove(): void {
  if (props.removable) {
    emit('remove');
  }
}
</script>

<template>
  <section class="aggregator-group">
    <div class="aggregator-group__head">
      <IssueFormItem
        class="aggregator-group__name"
        :node-id="nodeId"
        :path="`${base}/name`"
        :local-error="nameError"
      >
        <ElInput
          :model-value="group.name"
          :maxlength="FIELD_NAME_MAX_LENGTH"
          :placeholder="t('agentNodes.fields.groupName')"
          :aria-label="t('agentNodes.fields.groupName')"
          @update:model-value="setName"
        />
      </IssueFormItem>
      <IssueFormItem class="aggregator-group__mode" :node-id="nodeId" :path="`${base}/mode`">
        <ElSelect
          :model-value="group.mode ?? 'first'"
          :aria-label="t('agentNodes.fields.groupMode')"
          @update:model-value="setMode"
        >
          <ElOption
            v-for="mode in AGGREGATE_MODES"
            :key="mode"
            :value="mode"
            :label="t(`agentNodes.aggregator.modes.${mode}`)"
          />
        </ElSelect>
      </IssueFormItem>
      <!-- 能删时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
      <ElButton
        class="aggregator-group__remove"
        :icon="Delete"
        text
        :disabled="!removable || undefined"
        :aria-label="t('agentNodes.aggregator.removeGroup')"
        :title="t('agentNodes.aggregator.removeGroup')"
        @click="remove"
      />
    </div>
    <IssueFormItem class="aggregator-group__refs" :node-id="nodeId" :path="`${base}/refs`">
      <div class="aggregator-group__list">
        <IssueFormItem
          v-for="(item, at) in refs"
          :key="at"
          :node-id="nodeId"
          :path="`${base}/refs/${at}`"
        >
          <VariableSelect
            :model-value="item"
            :graph="graph"
            :node-id="nodeId"
            :types="typesAt(at)"
            :placeholder="t('agentNodes.fields.groupRef')"
            :aria-label="t('agentNodes.fields.groupRef')"
            @update:model-value="setRef(at, $event)"
          />
        </IssueFormItem>
        <VariableSelect
          v-if="canAdd"
          class="aggregator-group__add"
          :model-value="null"
          :graph="graph"
          :node-id="nodeId"
          :types="typesAt(refs.length)"
          :placeholder="t('agentNodes.fields.groupRef')"
          :aria-label="t('agentNodes.fields.groupRef')"
          @update:model-value="addRef"
        />
      </div>
    </IssueFormItem>
  </section>
</template>

<style scoped lang="scss">
.aggregator-group {
  padding: 12px 12px 0;
  margin-bottom: 12px;
  border: 1px solid var(--ap-border-color);
  border-radius: var(--el-border-radius-base);

  &__head {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 148px 32px;
    gap: 0 8px;
    align-items: start;
  }

  &__mode :deep(.el-select) {
    width: 100%;
  }

  &__remove {
    margin-top: 4px;
  }

  &__list {
    width: 100%;

    // 嵌在「变量」这一项里的各个引用：Element Plus 把嵌套的 form-item 间距清零，错误提示要留出位置
    :deep(.el-form-item) {
      margin-bottom: 18px;
    }
  }
}
</style>
