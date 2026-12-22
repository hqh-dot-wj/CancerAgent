<script setup lang="ts">
import { ElInput, ElTag } from 'element-plus';
import { computed, ref } from 'vue';

/**
 * 条目输入：已有的条目显示成可删的标签，输入框回车或失焦时加一条。
 * 单条长度由 maxlength 限定，条数到 max 时输入框收起；按 NFKC、不分大小写、空白合一去重。
 * 文档标签、同义词、相似问法、标题路径、调试面板的字符串数组输入共用。
 */
defineOptions({ name: 'TagListInput' });

const props = withDefaults(
  defineProps<{
    max: number;
    maxLength: number;
    placeholder: string;
    name?: string;
    disabled?: boolean;
  }>(),
  { name: undefined, disabled: false },
);

const items = defineModel<string[]>({ required: true });

const WHITESPACE = /\s+/gu;

const draft = ref('');
const full = computed(() => items.value.length >= props.max);

function foldKey(value: string): string {
  return value.normalize('NFKC').toLowerCase().replace(WHITESPACE, ' ');
}

function commit(): void {
  const value = draft.value.trim();
  draft.value = '';
  if (value === '' || full.value) {
    return;
  }
  const key = foldKey(value);
  if (!items.value.some((item) => foldKey(item) === key)) {
    items.value = [...items.value, value];
  }
}

function onEnter(event: Event): void {
  if ((event as KeyboardEvent).isComposing) {
    return;
  }
  event.preventDefault();
  commit();
}

function remove(index: number): void {
  items.value = items.value.filter((_, at) => at !== index);
}
</script>

<template>
  <div class="tag-list-input">
    <ElTag
      v-for="(item, index) in items"
      :key="item"
      type="info"
      :closable="!disabled"
      disable-transitions
      @close="remove(index)"
    >
      {{ item }}
    </ElTag>
    <ElInput
      v-if="!full && !disabled"
      v-model="draft"
      class="tag-list-input__draft"
      :name="name"
      :maxlength="maxLength"
      :placeholder="placeholder"
      :aria-label="placeholder"
      @keydown.enter="onEnter"
      @blur="commit"
    />
  </div>
</template>

<style scoped lang="scss">
.tag-list-input {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  width: 100%;

  :deep(.el-tag) {
    max-width: 100%;
  }

  :deep(.el-tag__content) {
    overflow: hidden;
    text-overflow: ellipsis;
  }

  &__draft {
    flex: 1;
    min-width: 160px;
  }
}
</style>
