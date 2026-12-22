<script setup lang="ts">
import { Delete, Plus, Rank } from '@element-plus/icons-vue';
import { ElButton, ElIcon, ElInput, useFormDisabled } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { Graph, NodeOf } from '../../dsl/types';
import { moveItem } from '../if_else/outletIds';
import {
  CLASS_DESCRIPTION_MAX_LENGTH,
  CLASS_NAME_MAX_LENGTH,
  CLASSES_MAX,
  CLASSES_MIN,
  classesOf,
  newClass,
  type QuestionClass,
} from './classes';

/**
 * 问题分类的类别列表：每行名称、描述，2–20 个；拖动左侧的手柄排序（手柄上按上下键也能挪）。
 * 改一格 emit 这一格（classes/<下标>/name）；增删、排序 emit 整个 classes。类别按下标作 key，问题路径不变。
 * 「至少 2 个」的问题（/config/classes）显示在「添加类别」下。只读跟着所在 ElForm 的 disabled。
 */
defineOptions({ name: 'ClassList' });

const props = defineProps<{
  graph: Graph;
  node: NodeOf<'question_classifier'>;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

/** 描述框随内容长高，最多这么几行 */
const DESCRIPTION_MAX_ROWS = 4;
const DESCRIPTION_ROWS = { minRows: 1, maxRows: DESCRIPTION_MAX_ROWS } as const;

const { t } = useI18n();
const isDisabled = useFormDisabled();
const dragging = ref(-1);

const classes = computed(() => classesOf(props.node));
const full = computed(() => classes.value.length >= CLASSES_MAX);
const removable = computed(() => classes.value.length > CLASSES_MIN);

function apply(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.node.id, ['classes', ...path], value));
}

function setClasses(next: readonly QuestionClass[]): void {
  apply([], next);
}

function add(): void {
  setClasses([...classes.value, newClass(props.graph, props.node)]);
}

function remove(index: number): void {
  setClasses(classes.value.filter((_, at) => at !== index));
}

function move(from: number, to: number): void {
  if (!isDisabled.value && from !== to && to >= 0 && to < classes.value.length) {
    setClasses(moveItem(classes.value, from, to));
  }
}

function onDragStart(index: number, event: DragEvent): void {
  dragging.value = index;
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('text/plain', String(index));
  }
}

function onDrop(index: number): void {
  if (dragging.value >= 0) {
    move(dragging.value, index);
  }
  dragging.value = -1;
}

function pointer(index: number, key: keyof QuestionClass): string {
  return `/config/classes/${index}/${key}`;
}
</script>

<template>
  <div class="class-list">
    <div
      v-for="(item, index) in classes"
      :key="index"
      class="class-list__row"
      :class="{ 'is-dragging': dragging === index }"
      @dragover.prevent
      @drop.prevent="onDrop(index)"
    >
      <span
        class="class-list__handle"
        :class="{ 'is-disabled': isDisabled }"
        role="button"
        :tabindex="isDisabled ? -1 : 0"
        :draggable="!isDisabled"
        :aria-label="t('agentLogic.classifier.drag')"
        :title="t('agentLogic.classifier.drag')"
        @dragstart="onDragStart(index, $event)"
        @dragend="dragging = -1"
        @keydown.up.prevent="move(index, index - 1)"
        @keydown.down.prevent="move(index, index + 1)"
      >
        <ElIcon><Rank /></ElIcon>
      </span>
      <IssueFormItem class="class-list__name" :node-id="node.id" :path="pointer(index, 'name')">
        <ElInput
          :model-value="item.name"
          :maxlength="CLASS_NAME_MAX_LENGTH"
          :placeholder="t('agentLogic.classifier.name')"
          :aria-label="t('agentLogic.classifier.name')"
          @update:model-value="apply([index, 'name'], $event)"
        />
      </IssueFormItem>
      <ElButton
        class="class-list__remove"
        :icon="Delete"
        text
        :disabled="!removable || undefined"
        :aria-label="t('agentLogic.classifier.remove')"
        :title="t('agentLogic.classifier.remove')"
        @click="remove(index)"
      />
      <IssueFormItem
        class="class-list__description"
        :node-id="node.id"
        :path="pointer(index, 'description')"
      >
        <ElInput
          type="textarea"
          :model-value="item.description"
          :autosize="DESCRIPTION_ROWS"
          :maxlength="CLASS_DESCRIPTION_MAX_LENGTH"
          :placeholder="t('agentLogic.classifier.description')"
          :aria-label="t('agentLogic.classifier.description')"
          @update:model-value="apply([index, 'description'], $event)"
        />
      </IssueFormItem>
    </div>
    <p v-if="classes.length === 0" class="class-list__empty">
      {{ t('agentLogic.classifier.empty') }}
    </p>
    <IssueFormItem class="class-list__add" :node-id="node.id" path="/config/classes">
      <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
        {{ t('agentLogic.classifier.add') }}
      </ElButton>
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.class-list {
  width: 100%;

  &__row {
    display: grid;
    grid-template-columns: 20px minmax(0, 1fr) 32px;
    gap: 0 8px;
    align-items: start;

    &.is-dragging {
      opacity: 0.5;
    }
  }

  &__handle {
    display: flex;
    align-items: center;
    justify-content: center;
    height: 32px;
    color: var(--ap-text-secondary);
    cursor: grab;
    border-radius: 4px;

    &:focus-visible {
      outline: 2px solid var(--el-color-primary);
    }

    &.is-disabled {
      cursor: not-allowed;
    }
  }

  &__remove {
    margin-top: 4px;
  }

  &__description {
    grid-column: 2;
  }

  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }

  &__add {
    margin-bottom: 0;
  }
}
</style>
