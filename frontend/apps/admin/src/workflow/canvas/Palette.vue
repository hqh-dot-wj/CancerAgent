<script setup lang="ts">
import { ElIcon, ElTooltip } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { nodeHintKey, useNodeNames } from '../controls/labels';
import type { NodeType } from '../dsl/types';
import { PALETTE_DRAG_TYPE, type PaletteGroup } from './palette';

/**
 * 节点库（admin-agent-v1.md 第 4.3、4.8 节）：按组列能新建的节点，悬停看这种节点做什么。
 * 拖到画布上放在松手处；点一下 emit pick，画布加在视野中央。只读画布不显示节点库。
 */
defineOptions({ name: 'CanvasPalette' });

defineProps<{ groups: readonly PaletteGroup[] }>();

const emit = defineEmits<{ pick: [type: NodeType] }>();

const { t, te } = useI18n();
const { typeName } = useNodeNames();
const HINT_DELAY_MS = 400;

function hintOf(type: NodeType): string {
  const key = nodeHintKey(type);
  return te(key) ? t(key) : '';
}

function onDragStart(event: DragEvent, type: NodeType): void {
  if (!event.dataTransfer) {
    return;
  }
  event.dataTransfer.setData(PALETTE_DRAG_TYPE, type);
  event.dataTransfer.effectAllowed = 'copy';
}
</script>

<template>
  <nav class="canvas-palette">
    <section v-for="group in groups" :key="group.name" class="canvas-palette__group">
      <h3 class="canvas-palette__title">{{ t(`agentCanvas.palette.groups.${group.name}`) }}</h3>
      <ElTooltip
        v-for="spec in group.specs"
        :key="spec.type"
        :content="hintOf(spec.type)"
        :disabled="!hintOf(spec.type)"
        placement="right"
        :show-after="HINT_DELAY_MS"
      >
        <button
          type="button"
          class="canvas-palette__item"
          draggable="true"
          :data-type="spec.type"
          @click="emit('pick', spec.type)"
          @dragstart="onDragStart($event, spec.type)"
        >
          <ElIcon class="canvas-palette__icon"><component :is="spec.icon" /></ElIcon>
          <span class="canvas-palette__name">{{ typeName(spec.type) }}</span>
        </button>
      </ElTooltip>
    </section>
  </nav>
</template>

<style scoped lang="scss">
.canvas-palette {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 12px;
  width: 168px;
  padding: 12px 8px;
  overflow: auto;
  background: var(--ap-bg-surface);
  border-right: 1px solid var(--ap-border-color);

  &__group {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  &__title {
    padding: 0 8px 4px;
    margin: 0;
    font-size: 12px;
    font-weight: 500;
    color: var(--ap-text-secondary);
  }

  &__item {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 6px 8px;
    font-size: 13px;
    color: var(--ap-text-primary);
    text-align: left;
    cursor: grab;
    background: none;
    border: none;
    border-radius: 4px;

    &:hover,
    &:focus-visible {
      outline: none;
      background: var(--el-fill-color-light);
    }
  }

  &__icon {
    flex: none;
    font-size: 16px;
    color: var(--el-color-primary);
  }

  &__name {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}
</style>
