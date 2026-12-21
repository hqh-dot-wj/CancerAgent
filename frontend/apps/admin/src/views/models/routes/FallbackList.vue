<script setup lang="ts">
import { ArrowDown, ArrowUp, Close, Rank } from '@element-plus/icons-vue';
import { ElButton, ElIcon, ElOption, ElSelect } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ModelOut } from '@/api/modelHub';
import { moveItem } from './routeForm';

defineOptions({ name: 'FallbackList' });

/**
 * 备用模型：从下拉里逐个添加，列表按顺序排列（主模型失败时依次换）；
 * 拖动手柄或上移、下移调整顺序。choices 是可选的模型（已按类别过滤、去掉了主模型）。
 */
const props = defineProps<{
  choices: readonly ModelOut[];
  disabled?: boolean;
}>();

const ids = defineModel<string[]>({ required: true });

const { t } = useI18n();
const dragging = ref(-1);

const addable = computed(() => props.choices.filter((model) => !ids.value.includes(model.id)));

function labelOf(id: string): string {
  const model = props.choices.find((item) => item.id === id);
  return model ? `${model.display_name} · ${model.model_name}` : id;
}

function add(id: unknown): void {
  if (typeof id === 'string' && id && !ids.value.includes(id)) {
    ids.value = [...ids.value, id];
  }
}

function move(from: number, to: number): void {
  ids.value = moveItem(ids.value, from, to);
}

function remove(index: number): void {
  ids.value = ids.value.filter((_, position) => position !== index);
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
</script>

<template>
  <div class="fallback-list">
    <ElSelect
      model-value=""
      class="fallback-list__add"
      :placeholder="t('models.routes.form.addFallback')"
      :aria-label="t('models.routes.form.addFallback')"
      :disabled="disabled || addable.length === 0"
      filterable
      @update:model-value="add"
    >
      <ElOption
        v-for="model in addable"
        :key="model.id"
        :value="model.id"
        :label="`${model.display_name} · ${model.model_name}`"
      />
    </ElSelect>
    <ol v-if="ids.length > 0" class="fallback-list__items">
      <li
        v-for="(id, index) in ids"
        :key="id"
        class="fallback-list__item"
        :class="{ 'is-dragging': dragging === index }"
        :data-id="id"
        draggable="true"
        @dragstart="onDragStart(index, $event)"
        @dragover.prevent
        @drop.prevent="onDrop(index)"
        @dragend="dragging = -1"
      >
        <ElIcon class="fallback-list__handle"><Rank /></ElIcon>
        <span class="fallback-list__name">{{ labelOf(id) }}</span>
        <ElButton
          link
          :icon="ArrowUp"
          :disabled="index === 0"
          :aria-label="t('models.routes.form.moveUp')"
          @click="move(index, index - 1)"
        />
        <ElButton
          link
          :icon="ArrowDown"
          :disabled="index === ids.length - 1"
          :aria-label="t('models.routes.form.moveDown')"
          @click="move(index, index + 1)"
        />
        <ElButton
          link
          :icon="Close"
          :aria-label="t('models.routes.form.remove')"
          @click="remove(index)"
        />
      </li>
    </ol>
  </div>
</template>

<style scoped lang="scss">
.fallback-list {
  width: 100%;

  &__items {
    padding: 0;
    margin: 8px 0 0;
    list-style: none;
  }

  &__item {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 4px 8px;
    background: var(--ap-bg-surface);
    border: 1px solid var(--ap-border-color);
    border-radius: 4px;

    & + & {
      margin-top: 4px;
    }

    &.is-dragging {
      opacity: 0.5;
    }
  }

  &__handle {
    color: var(--ap-text-secondary);
    cursor: grab;
  }

  &__name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  :deep(.el-button + .el-button) {
    margin-left: 0;
  }
}
</style>
