<script setup lang="ts">
import { ElOption, ElSelect } from 'element-plus';
import { computed, onMounted, shallowReactive, shallowRef, watch } from 'vue';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { KB_IDS_MAX } from './bounds';
import { rememberKnowledgeBases } from './kbNames';
import { describeKnowledgeBases, kbUsable, listUsableKnowledgeBases } from './usable';

/**
 * 选知识库（admin-agent-v1.md 第 3.3、4.5 节）：远程按名字搜，多选，只列自己能用的，最多 10 个。
 * 已选、却不能用的（别的编辑者选的、被删了、权限被收回）照样保留：取得到名字就显示名字，
 * 取不到显示 ID，控件标红；问题列表里对应 KB_NOT_USABLE、KB_NOT_FOUND。
 * 搜到、取到的库顺手记进卡片用的名字缓存（kbNames.ts），画布卡片不用再查。
 */
defineOptions({ name: 'KnowledgeBaseSelect' });

const props = withDefaults(
  defineProps<{
    modelValue: readonly string[];
    max?: number;
    placeholder?: string;
    disabled?: boolean;
  }>(),
  { max: KB_IDS_MAX, placeholder: undefined, disabled: false },
);

const emit = defineEmits<{ 'update:modelValue': [value: string[]] }>();

interface Choice {
  value: string;
  label: string;
}

/** 搜索结果 */
const found = shallowRef<KnowledgeBaseOut[]>([]);
/** 见过的库：id → 库；取不到的为 null */
const known = shallowReactive(new Map<string, KnowledgeBaseOut | null>());
const searching = useLatestLoad();
const describing = useLatestLoad();

function runSearch(q: string): Promise<void> {
  return searching.run(
    (signal) => listUsableKnowledgeBases(q, signal),
    (items) => {
      found.value = items;
      items.forEach((kb) => known.set(kb.id, kb));
      rememberKnowledgeBases(items);
    },
  );
}

function describeMissing(ids: readonly string[]): void {
  const missing = ids.filter((id) => !known.has(id));
  if (missing.length > 0) {
    void describing.run(
      (signal) => describeKnowledgeBases(missing, signal),
      (result) => {
        result.forEach((kb, id) => known.set(id, kb));
        rememberKnowledgeBases([...result.values()].filter((kb) => kb !== null));
      },
    );
  }
}

// 先搜一页，搜不到的已选项再逐个取
onMounted(async () => {
  await runSearch('');
  describeMissing(props.modelValue);
});

watch(() => props.modelValue, describeMissing);

const choices = computed<Choice[]>(() => {
  const selected = props.modelValue.map((id) => ({ value: id, label: known.get(id)?.name ?? id }));
  const rest = found.value
    .filter((kb) => !props.modelValue.includes(kb.id))
    .map((kb) => ({ value: kb.id, label: kb.name }));
  return [...selected, ...rest];
});

/** 还没取到的先不标红 */
const unusable = computed(() =>
  props.modelValue.some((id) => {
    const kb = known.get(id);
    return kb === null || (kb !== undefined && !kbUsable(kb));
  }),
);
</script>

<template>
  <!-- disabled 为 false 时传 undefined：Element Plus 的 useFormDisabled 用 ??，显式的 false 会盖过 ElForm 的 disabled -->
  <ElSelect
    :model-value="[...modelValue]"
    class="knowledge-base-select"
    :class="{ 'is-unusable': unusable }"
    multiple
    filterable
    remote
    remote-show-suffix
    :remote-method="runSearch"
    :multiple-limit="max"
    :loading="searching.loading"
    :placeholder="placeholder"
    :aria-label="placeholder"
    :disabled="disabled || undefined"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <ElOption v-for="c in choices" :key="c.value" :value="c.value" :label="c.label" />
  </ElSelect>
</template>

<style scoped lang="scss">
.knowledge-base-select {
  width: 100%;

  &.is-unusable {
    --el-border-color: var(--el-color-danger);
    --el-border-color-hover: var(--el-color-danger);
  }
}
</style>
