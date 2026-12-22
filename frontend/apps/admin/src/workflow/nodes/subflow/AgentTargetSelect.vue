<script setup lang="ts">
import { ElOption, ElSelect } from 'element-plus';
import { computed, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AgentKind, AgentListItem } from '@/api/agents';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { useAgentTools } from '@/views/agents/bindings/useAgentTools';
import {
  agentBrief,
  agentIoProblem,
  listUsableAgents,
  rememberAgents,
  useAgentIo,
} from './agentIo';

/**
 * 选目标智能体（子流程节点、智能体工具，agent-v1.md 第 28.1、28.4 节）：远程按名字搜，只列自己能用、
 * 发布过的（action=use、published=true），不列正在编辑的这个智能体。打开下拉时搜一页，输入时按名字搜；
 * 选项旁是类型（对话型、任务型）。
 * 已选的显示名字（agentIo 的缓存：io-schema 或搜到的），取不到时显示 ID；io-schema 被拒（不存在、不能用、
 * 没发布）时控件标红，对应发布校验的 SUBFLOW_NOT_FOUND 等。
 */
defineOptions({ name: 'AgentTargetSelect' });

const props = withDefaults(
  defineProps<{
    modelValue: string;
    placeholder?: string;
    disabled?: boolean;
  }>(),
  { placeholder: undefined, disabled: false },
);

const emit = defineEmits<{ 'update:modelValue': [value: string] }>();

interface Choice {
  readonly value: string;
  readonly label: string;
  readonly kind: AgentKind | null;
}

const { t } = useI18n();
const self = useAgentTools()?.agentId ?? null;
const found = shallowRef<readonly AgentListItem[]>([]);
const searching = useLatestLoad();

useAgentIo(() => [props.modelValue]);

function runSearch(q: string): Promise<void> {
  return searching.run(
    (signal) => listUsableAgents(q, signal),
    (items) => {
      found.value = items.filter((item) => item.id !== self);
      rememberAgents(items);
    },
  );
}

const choices = computed<Choice[]>(() => {
  const id = props.modelValue;
  const brief = agentBrief(id);
  const selected = id ? [{ value: id, label: brief?.name ?? id, kind: brief?.kind ?? null }] : [];
  const rest = found.value
    .filter((item) => item.id !== id)
    .map((item) => ({ value: item.id, label: item.name, kind: item.kind }));
  return [...selected, ...rest];
});

const unusable = computed(() => agentIoProblem(props.modelValue) !== null);

function select(value: unknown): void {
  if (typeof value === 'string' && value !== props.modelValue) {
    emit('update:modelValue', value);
  }
}
</script>

<template>
  <!-- disabled 为 false 时传 undefined：显式的 false 会盖过 ElForm 的 disabled -->
  <ElSelect
    :model-value="modelValue"
    class="agent-target-select"
    :class="{ 'is-unusable': unusable }"
    filterable
    remote
    remote-show-suffix
    :remote-method="runSearch"
    :loading="searching.loading"
    :placeholder="placeholder"
    :aria-label="placeholder"
    :no-data-text="t('agentNodes.subflow.noAgents')"
    :disabled="disabled || undefined"
    @update:model-value="select"
  >
    <ElOption v-for="c in choices" :key="c.value" :value="c.value" :label="c.label">
      <span class="agent-target-select__option">
        <span class="agent-target-select__name">{{ c.label }}</span>
        <span v-if="c.kind" class="agent-target-select__kind">{{
          t(`agents.kinds.${c.kind}`)
        }}</span>
      </span>
    </ElOption>
  </ElSelect>
</template>

<style scoped lang="scss">
.agent-target-select {
  width: 100%;

  &.is-unusable {
    --el-border-color: var(--el-color-danger);
    --el-border-color-hover: var(--el-color-danger);
  }

  &__option {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
  }

  &__name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  &__kind {
    flex: none;
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }
}
</style>
