<script setup lang="ts">
import { ElOption, ElSelect } from 'element-plus';
import { computed, onMounted, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { showProblem } from '@/api/problem';
import { listUsableTools, type ToolUsableItem } from '@/api/toolBindings';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { TOOL_SEARCH_MAX_LENGTH } from './bindingForm';
import { BINDING_KINDS, type BindingKind, KIND_TEXTS } from './bindingKinds';

/**
 * 「添加工具」的第一步：选一个有使用权、已启用的工具（GET /tools?action=use&status=enabled），
 * 输入时按名称远程搜索，只采纳最后一次的结果。给了 kind 时只列这一类：接口一次只能按一种类型筛，
 * 有几种就查几次；不在前端过滤，免得一页都是别的类型时列成空的。
 */
defineOptions({ name: 'BindingToolSelect' });

const props = defineProps<{ toolId: string; kind?: BindingKind }>();

const emit = defineEmits<{ pick: [tool: ToolUsableItem | null] }>();

const { t } = useI18n();
const texts = computed(() => KIND_TEXTS[props.kind ?? 'tool']);
const options = shallowRef<readonly ToolUsableItem[]>([]);
const load = useLatestLoad({ onError: showProblem });

async function fetchTools(q: string | undefined, signal: AbortSignal): Promise<ToolUsableItem[]> {
  const query = { q, status: 'enabled' } as const;
  const types = props.kind ? BINDING_KINDS[props.kind].types : [];
  const pages = await Promise.all(
    types.length > 0
      ? types.map((type) => listUsableTools({ ...query, type }, signal))
      : [listUsableTools(query, signal)],
  );
  return pages.flatMap((page) => page.items);
}

function search(query: string): void {
  const q = query.trim().slice(0, TOOL_SEARCH_MAX_LENGTH) || undefined;
  void load.run(
    (signal) => fetchTools(q, signal),
    (items) => {
      options.value = items;
    },
  );
}

function pick(id: string): void {
  emit('pick', options.value.find((tool) => tool.id === id) ?? null);
}

onMounted(() => search(''));
</script>

<template>
  <ElSelect
    :model-value="toolId"
    filterable
    remote
    :remote-method="search"
    :loading="load.loading"
    :placeholder="t(texts.name)"
    :aria-label="t(texts.name)"
    :no-data-text="t(texts.noTools)"
    @update:model-value="pick"
  >
    <ElOption v-for="tool in options" :key="tool.id" :value="tool.id" :label="tool.name" />
  </ElSelect>
</template>
