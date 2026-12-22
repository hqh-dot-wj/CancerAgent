<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { Point } from '../dsl/structure';
import type { NodeMenuAction } from './menuActions';

/**
 * 节点的右键菜单（admin-agent-v1.md 第 4.4 节）：画布按权限和运行的桥算好有哪几项，这里只负责显示。
 * 出现在右键的位置（相对画布左上角），打开时聚焦第一项；点菜单外、按 Esc 关闭。
 */
defineOptions({ name: 'NodeMenu' });

defineProps<{
  position: Point;
  actions: readonly NodeMenuAction[];
}>();

const emit = defineEmits<{ select: [action: NodeMenuAction]; close: [] }>();

const { t } = useI18n();
const root = ref<HTMLElement>();

function onPointerDown(event: PointerEvent): void {
  if (!root.value?.contains(event.target as Node)) {
    emit('close');
  }
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.stopPropagation();
    emit('close');
  }
}

onMounted(() => {
  document.addEventListener('pointerdown', onPointerDown, true);
  void nextTick(() => root.value?.querySelector('button')?.focus());
});

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onPointerDown, true);
});
</script>

<template>
  <div
    ref="root"
    class="node-menu"
    role="menu"
    :style="{ left: `${position.x}px`, top: `${position.y}px` }"
    @keydown="onKeydown"
    @contextmenu.prevent
  >
    <button
      v-for="action in actions"
      :key="action"
      type="button"
      role="menuitem"
      class="node-menu__item"
      :class="{ 'is-danger': action === 'delete' }"
      @click="emit('select', action)"
    >
      {{ t(`agentCanvas.node.menu.${action}`) }}
    </button>
  </div>
</template>

<style scoped lang="scss">
.node-menu {
  position: absolute;
  z-index: 10;
  display: flex;
  flex-direction: column;
  min-width: 140px;
  padding: 4px 0;
  background: var(--el-bg-color-overlay);
  border: 1px solid var(--el-border-color-light);
  border-radius: 4px;
  box-shadow: var(--el-box-shadow-light);

  &__item {
    padding: 6px 16px;
    font-size: 14px;
    line-height: 22px;
    color: var(--el-text-color-regular);
    text-align: left;
    cursor: pointer;
    background: none;
    border: none;

    &:hover,
    &:focus-visible {
      color: var(--el-color-primary);
      outline: none;
      background: var(--el-color-primary-light-9);
    }

    &.is-danger {
      color: var(--el-color-danger);
    }
  }
}
</style>
