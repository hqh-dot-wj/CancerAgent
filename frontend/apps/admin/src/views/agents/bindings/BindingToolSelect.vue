<script setup lang="ts">
import { ElOption, ElSelect } from 'element-plus';
import { onMounted, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { showProblem } from '@/api/problem';
import { listUsableTools, type ToolUsableItem } from '@/api/toolBindings';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { TOOL_SEARCH_MAX_LENGTH } from './bindingForm';

/**
 * 「添加工具」的第一步：选一个有使用权、已启用的工具（GET /tools?action=use&status=enabled），
 * 输入时按名称远程搜索，只采纳最后一次的结果。
 */
defineOptions({ name: 'BindingToolSelect' });

defineProps<{ toolId: string }>();

const emit = defineEmits<{ pick: [tool: ToolUsableItem | null] }>();

const { t } = useI18n();
const options = shallowRef<readonly ToolUsableItem[]>([]);
const load = useLatestLoad({ onError: showProblem });

function search(query: string): void {
  const q = query.trim().slice(0, TOOL_SEARCH_MAX_LENGTH) || undefined;
  void load.run(
    (signal) => listUsableTools({ q, status: 'enabled' }, signal),
    (page) => {
      options.value = page.items;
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
    :placeholder="t('agentTools.dialog.tool')"
    :aria-label="t('agentTools.dialog.tool')"
    :no-data-text="t('agentTools.dialog.noTools')"
    @update:model-value="pick"
  >
    <ElOption v-for="tool in options" :key="tool.id" :value="tool.id" :label="tool.name" />
  </ElSelect>
</template>
